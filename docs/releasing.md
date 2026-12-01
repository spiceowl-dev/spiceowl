# Publishing SpiceOwl to PyPI / 发布到 PyPI 指南

SpiceOwl ships a zero-secret **OIDC Trusted Publishing** workflow at [`.github/workflows/publish-pypi.yml`](../.github/workflows/publish-pypi.yml) so maintainers can publish official releases without storing long-lived PyPI API tokens.

---

## 1. One-Time PyPI Trusted Publisher Setup (2 minutes)

1. Sign in to [PyPI](https://pypi.org/manage/account/publishing/) (and optionally [TestPyPI](https://test.pypi.org/manage/account/publishing/)).
2. Under **Add a new pending publisher**, enter:
   - **PyPI Project Name**: `spiceowl`
   - **Owner**: `spiceowl-dev`
   - **Repository name**: `spiceowl`
   - **Workflow name**: `publish-pypi.yml`
   - **Environment name**: `pypi` (and `testpypi` on TestPyPI)
3. In GitHub repository **Settings → Environments**, create environments named `pypi` (and optionally `testpypi`) if they do not exist yet.

---

## 2. Cutting a Release

1. Update the version string identically in both files:
   - [`pyproject.toml`](../pyproject.toml) (`version = "X.Y.Z"`)
   - [`src/spiceowl/__init__.py`](../src/spiceowl/__init__.py) (`__version__ = "X.Y.Z"`)
2. (Optional) Dry-run to TestPyPI via GitHub Actions → **Publish to PyPI** → **Run workflow** (`target = testpypi`).
3. Create and publish a GitHub Release tagged `vX.Y.Z` (e.g. `v0.3.0a1` or `v0.3.0`).
4. GitHub Actions automatically verifies tag/version parity, builds sdist + wheel, runs `twine check --strict`, smoke-tests the wheel in a zero-dependency virtualenv, and publishes to PyPI.

Once live on PyPI, users on macOS, Linux, and Windows can install or run SpiceOwl with:

```bash
pip install spiceowl
# or isolated CLI tool install
uv tool install spiceowl
pipx install spiceowl
# or instant ephemeral execution
uvx spiceowl --version
```
