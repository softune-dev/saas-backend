"""Shared test fixtures.

IMPORTANT: these tests run against your REAL Supabase database, not a fake one.

That is a deliberate tradeoff. A mocked database would not exercise the things
most likely to break — the actual constraints, cascades, citext behaviour and
index-backed queries that migrations/*.sql define. Testing against the real
engine is the only way to know those work.

To keep it safe, every test creates its OWN tenant with a random email, and the
fixture deletes that tenant afterwards. Because every table cascades from
tenants, one DELETE removes all traces. Tests never touch each other's data and
never leave residue behind.
"""

import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.crud import create_tenant_owner_and_site
from app.db import SessionLocal, engine
from app.main import app
from app.models import DeletedAccount, Tenant, Template
from app.security import create_access_token


@pytest.fixture(autouse=True)
def _no_recaptcha_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests post logins and contact forms with no captcha token. With a real
    RECAPTCHA_SECRET_KEY in .env (as on a production-like machine) those
    requests are refused with 400, which failed unrelated tests. A blank key
    is the app's documented "skip verification" mode (app/recaptcha.py)."""
    from app.config import settings

    monkeypatch.setattr(settings, "recaptcha_secret_key", "")
    monkeypatch.setattr(settings, "recaptcha_v2_secret_key", "")


@pytest.fixture(autouse=True)
async def _dispose_engine() -> AsyncGenerator[None, None]:
    """Close pooled database connections after every test.

    WHY THIS IS NECESSARY (and why omitting it produces baffling errors):
    pytest-asyncio gives each test its own event loop, but `engine` is created
    once at import time and its connection pool binds sockets to whichever loop
    was running when they opened. A connection pooled during test 1 is reused in
    test 2 under a DIFFERENT loop, and asyncpg raises

        RuntimeError: Task got Future attached to a different loop

    seemingly at random, usually in whichever test happens to run second.

    Disposing after each test forces fresh connections. It costs a reconnect per
    test — noticeable over the network to Supabase, but correctness first.
    """
    yield
    await engine.dispose()


@pytest.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    """Unauthenticated HTTP client wired straight to the app.

    ASGITransport calls the app in-process — no network, no running uvicorn
    needed. Tests are fast and you can run them while the dev server is stopped.
    """
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac


class Account:
    """A registered tenant plus a ready-to-use authorised client."""

    def __init__(
        self,
        client: AsyncClient,
        email: str,
        tenant_id: str,
        token: str,
        site_id: str = "",
        subdomain: str = "",
    ):
        self.client = client
        self.email = email
        self.tenant_id = tenant_id
        self.token = token
        # The site created with the account. A free tenant cannot create a
        # second one, so tests of plan limits reuse this instead.
        self.site_id = site_id
        self.subdomain = subdomain
        self.headers = {"Authorization": f"Bearer {token}"}

    async def get(self, url: str, **kw):
        return await self.client.get(url, headers=self.headers, **kw)

    async def post(self, url: str, **kw):
        return await self.client.post(url, headers=self.headers, **kw)

    async def patch(self, url: str, **kw):
        return await self.client.patch(url, headers=self.headers, **kw)

    async def delete(self, url: str, **kw):
        return await self.client.delete(url, headers=self.headers, **kw)


async def _register(client: AsyncClient, plan: str = "starter") -> Account:
    """Create a brand-new isolated tenant. Random email so parallel runs never clash.

    POST /auth/register no longer exists (public self-signup was closed —
    this is a paid-only service; accounts are created directly via
    crud.create_tenant_owner_and_site, same as scripts/create_account.py
    does after payment is received). Calling that function directly here is
    the fixture's equivalent of "signing up" — it's the same account-
    creation path production uses now, just invoked in-process instead of
    over HTTP, since there's no public endpoint left to hit.
    """
    suffix = uuid.uuid4().hex[:12]
    # .test is an RFC 2606 reserved TLD — email_validator (used by pydantic's
    # EmailStr on RegisterIn) rejects it outright, so a fixture email can't
    # use it even though it reads like the obvious choice for test data.
    email = f"test-{suffix}@softune-test-fixtures.dev"
    async with SessionLocal() as db:
        user, _site = await create_tenant_owner_and_site(
            db,
            email=email,
            password="test-password-123",
            workspace_name=f"Test WS {suffix}",
            # Not "demo" — app/security.py's block_demo_writes 403s every
            # mutating request from a demo-plan tenant, which would break
            # every fixture-based test that writes anything (i.e. almost
            # all of them). Tests that specifically need demo-plan behavior
            # (test_auth.py) create their own tenant inline instead of
            # using this fixture.
            plan=plan,
            template_key="aurora",
            site_name=f"Test Site {suffix}",
            subdomain=f"test-fixture-{suffix}",
            full_name="Test User",
        )
    token = create_access_token(user.id, user.tenant_id, user.role)
    return Account(
        client, email, str(user.tenant_id), token, str(_site.id), _site.subdomain
    )


async def _cleanup(tenant_ids: list[str]) -> None:
    """One DELETE per tenant removes every row it owns, via ON DELETE CASCADE.
    deleted_accounts has no foreign key, so a test's records are removed by id."""
    async with SessionLocal() as db:
        for tid in tenant_ids:
            await db.execute(delete(Tenant).where(Tenant.id == tid))
            await db.execute(delete(DeletedAccount).where(DeletedAccount.tenant_id == tid))
        await db.commit()


@pytest.fixture
async def account(client: AsyncClient) -> AsyncGenerator[Account, None]:
    """A logged-in tenant. Deleted after the test."""
    acct = await _register(client)
    yield acct
    await _cleanup([acct.tenant_id])


@pytest.fixture
async def account_factory(
    client: AsyncClient,
) -> AsyncGenerator[Callable[..., Awaitable[Account]], None]:
    """Create tenants on a chosen plan: `await account_factory("growth")`.
    Every tenant it made is deleted afterwards."""
    made: list[str] = []

    async def make(plan: str = "starter") -> Account:
        acct = await _register(client, plan)
        made.append(acct.tenant_id)
        return acct

    yield make
    await _cleanup(made)


@pytest.fixture
async def two_accounts(
    client: AsyncClient,
) -> AsyncGenerator[tuple[Account, Account], None]:
    """Two unrelated tenants — the fixture the isolation tests are built on.
    Business, because those tests open a second store per tenant and every
    plan's store limit applies (FREE_PLAN_ENABLED); isolation does not depend
    on the plan."""
    a = await _register(client, "business")
    b = await _register(client, "business")
    yield a, b
    await _cleanup([a.tenant_id, b.tenant_id])


@pytest.fixture
async def template_id() -> str:
    """Any active template, from the seed data.

    Fails with a clear instruction rather than a confusing IndexError if the seed
    migration has not been run yet.
    """
    async with SessionLocal() as db:
        row = (
            await db.execute(select(Template.id).where(Template.is_active).limit(1))
        ).scalar_one_or_none()
    assert row is not None, (
        "No templates found. Run migrations/004_seed.sql in the Supabase SQL Editor."
    )
    return str(row)


@pytest.fixture
async def site(account: Account, template_id: str) -> dict:
    """The site belonging to `account`, ready to hang pages and products off.
    Its own store, made with the account: Starter has room for one only."""
    response = await account.get(f"/sites/{account.site_id}")
    assert response.status_code == 200, f"site read failed: {response.text}"
    return response.json()


@pytest.fixture(autouse=True)
def _free_image_allowance_on(monkeypatch):
    """The shipped default is 0 (AI images off for Free; see
    config.onboarding_free_images). Most tests exercise the allowance itself,
    so they run with it on; the kill-switch tests set it to 0 explicitly."""
    from app.config import settings

    monkeypatch.setattr(settings, "onboarding_free_images", 5)
