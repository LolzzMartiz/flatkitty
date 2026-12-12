"""Plans and module invites.

Operator (OPERATOR_ADMIN=1 and OPERATOR_EMAIL, else 404): list plans, create a module-scoped invite that creates a
new household on a plan, change a household's plan/modules/limits. Household owner: read their own plan and usage.
Owners cannot change a plan and can only invite within their household's modules (people_api).
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import config, control, mailer, modules, quota, tenancy


class OperatorInvite(BaseModel):
    email: str
    plan: str = "nebula-only"
    modules: list[str] | None = None  # overrides the plan's module set
    household: str | None = None


class PlanChange(BaseModel):
    plan: str
    modules: list[str] | None = None
    limits: dict[str, int] | None = None


def make_router(operator_dep, owner_dep):
    r = APIRouter()

    @r.get("/api/household/plan")
    def my_plan(_=Depends(owner_dep)):
        tid = tenancy.current()
        if not tid or config.MODE == "single":
            return {"plan": modules.DEFAULT_PLAN, "modules": list(modules.ALL), "limits": {}, "usage": {}}
        with control.tx() as c:
            e = modules.tenant_entitlements(c, tid)
        return {**e, "usage": quota.usage(tid)}

    @r.get("/api/operator/plans")
    def plans(_=Depends(operator_dep)):
        return {"plans": modules.PLANS, "modules": {k: v["label"] for k, v in modules.REGISTRY.items()}}

    @r.post("/api/operator/invites")
    def invite(body: OperatorInvite, me=Depends(operator_dep)):
        email = control.norm_email(body.email)
        if "@" not in email or len(email) > 254:
            raise HTTPException(400, "Enter a valid email address")
        if body.plan not in modules.PLANS:
            raise HTTPException(400, f"unknown plan: {body.plan}. Known: {', '.join(modules.PLANS)}")
        mods = modules.clean_modules(body.modules) if body.modules is not None else None
        with control.tx() as c:
            control.add_invite(c, email, "", None, modules=mods, plan=body.plan,
                               household=(body.household or "").strip()[:60] or None)
        mailer.send(email, "You're invited to FlatSplit",
                    f"You've been invited to FlatSplit ({modules.PLANS[body.plan]['label']} access).\n\n"
                    f"Sign in with this email address (a one-time code is sent to it): {config.PUBLIC_URL or '/'}\n")
        return {"ok": True, "email": email, "plan": body.plan,
                "modules": mods if mods is not None else modules.PLANS[body.plan]["modules"]}

    @r.get("/api/operator/households")
    def households(_=Depends(operator_dep)):
        with control.tx() as c:
            rows = c.execute("SELECT id, name FROM tenants WHERE status='active' ORDER BY created").fetchall()
            return {"households": [{"id": t["id"], "name": t["name"], **modules.tenant_entitlements(c, t["id"])}
                                   for t in rows]}

    @r.patch("/api/operator/households/{tid}/plan")
    def change_plan(tid: str, body: PlanChange, _=Depends(operator_dep)):
        if not tenancy.valid_id(tid):
            raise HTTPException(404, "No such household")
        with control.tx() as c:
            if not c.execute("SELECT 1 FROM tenants WHERE id=?", (tid,)).fetchone():
                raise HTTPException(404, "No such household")
            modules.set_tenant_plan(c, tid, body.plan, body.modules, body.limits)
            return {"ok": True, **modules.tenant_entitlements(c, tid)}

    return r
