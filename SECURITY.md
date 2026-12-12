# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately using GitHub Security Advisories:
go to the repository's **Security** tab and choose **Report a vulnerability**.
Do not open a public issue or pull request for a security problem.

Include what you found, the affected version or commit, steps to reproduce, and the impact you expect.
We aim to acknowledge reports within a few days and will keep you updated until a fix is released.
Please allow a reasonable time to fix the issue before public disclosure.

## Scope

In scope: the code in this repository and its default configuration.
Out of scope: problems in your own deployment (exposed ports, weak secrets, outdated hosts) and
vulnerabilities in third-party dependencies that are not reachable through FlatSplit.

## Operators

Keep `.env` private, use strong random secrets, and follow [DEPLOY.md](DEPLOY.md).
