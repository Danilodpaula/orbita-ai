# Branching strategy

The repository follows trunk-based development.

- `main`: protected and releasable.
- `feat/<scope>`: product behavior.
- `fix/<scope>`: bug fixes.
- `chore/<scope>`: infrastructure and maintenance.
- `docs/<scope>`: documentation-only changes.

Rules:

1. Open a pull request into `main`.
2. Require the CI workflow.
3. Prefer squash merge.
4. Delete merged branches.
5. Release with semantic tags such as `v0.1.0`.
6. Never push credentials or generated `.env` files.
