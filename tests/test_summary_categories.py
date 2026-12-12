"""T-0507: the phone home asks for a small per-category summary instead of last month's whole expense list."""
from tests.saas_fixture import SaasCase


class SummaryCategories(SaasCase):
    def test_requires_login(self):
        self.make_owner()
        self.assertEqual(self.client("10.7.7.7").get("/api/summary/categories?month=2026-11&upto=30").status_code, 401)

    def test_returns_small_category_map_for_own_household(self):
        a = self.make_owner()
        r = a.get("/api/summary/categories?month=2026-11&upto=30")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"month": "2026-11", "by_category": {}})

    def test_clamps_upto(self):
        a = self.make_owner()
        self.assertEqual(a.get("/api/summary/categories?month=2026-11&upto=9999").status_code, 200)
