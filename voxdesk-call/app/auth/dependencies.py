"""
Reusable security dependencies.

Route handlers never parse a token, never read a role string, and never take
a tenant id from the client. They declare what they need:

    @router.get("/tenants/{tenant_id}/leads")
    async def list_leads(
        ctx: TenantContext = Depends(require_permission(Permission.LEAD_READ)),
    ): ...

`ctx.tenant_id` comes from the signed JWT. When a route also carries
`{tenant_id}` in its path, `tenant_path_guard` compares the two and rejects a
mismatch, so an authenticated user cannot reach another tenant by editing the
URL.
"""
from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import structlog
from fastapi import Depends, HTTPException, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import tokens
from app.auth.identity.models import UserSession
from app.auth.identity.principals import AuthenticatedPrincipal
from app.auth.identity.service import IdentityContext, load_identity_context
from app.auth.jwt import TokenError, decode_access_token
from app.auth.permissions import Permission, is_read_permission
from app.auth.rbac import has_permission, role_level
from app.auth.service import record_audit
from app.core.config import settings
from app.db.models import AuditAction, Tenant, User, UserRole
from app.db.session import get_session

log = structlog.get_logger()

# auto_error=False so a missing header produces our own 401 with a
# WWW-Authenticate hint rather than FastAPI's default 403.
_bearer = HTTPBearer(auto_error=False)

_UNAUTHENTICATED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


def _forbidden(detail: str = "Insufficient permissions") -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


@dataclass(frozen=True)
class TenantContext:
    """Everything a protected handler is allowed to trust.

    ``user`` is always a real ``users`` row. For a machine credential it is the
    human the credential is attributed to — its owner, or the service account's
    creator — so tenant isolation and the audit trail keep working without a
    phantom account. The machine's own limits are the ``scopes`` field, and
    ``is_machine`` is what a route checks when it must be a person.
    """
    user: User
    tenant: Tenant
    auth_method: str = "password"
    session_id: uuid.UUID | None = None
    scopes: frozenset[str] | None = None
    api_key_id: uuid.UUID | None = None
    service_account_id: uuid.UUID | None = None
    credential_name: str = ""
    #: Loaded from the tenant row. Never read from a JWT claim, so tokens
    #: issued before organizations existed stay valid and cannot name a parent.
    organization_id: uuid.UUID | None = None
    #: Set only for an environment-bound machine credential. Human requests
    #: continue to select environments through the existing server-side
    #: selection contract rather than a client-controlled header.
    environment_id: uuid.UUID | None = None
    environment_role: UserRole | None = None
    #: ``active`` when no membership row exists (legacy). ``revoked`` never
    #: reaches a handler. ``suspended`` keeps read permissions only.
    membership_status: str = "active"
    #: PART 16 / P16-01: permissions granted by the tenant's own roles, on top of
    #: the built-in role. Empty for a tenant that has never created one, which is
    #: the common case (and the only case that costs no query — see
    #: ``_custom_role_permissions``).
    custom_permissions: frozenset[Permission] = frozenset()
    #: The custom roles behind those permissions, for the "effective
    #: permissions" preview and for audit rows.
    custom_roles: tuple[str, ...] = ()

    @property
    def tenant_id(self) -> uuid.UUID:
        return self.tenant.id

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id

    @property
    def role(self) -> UserRole:
        return self.environment_role or self.user.role

    @property
    def is_machine(self) -> bool:
        return self.auth_method in ("api_key", "service_account", "scim")

    def can(self, permission: Permission) -> bool:
        """Role ∪ custom roles, then scopes, then membership status.

        Order matters: a machine credential's ``scopes`` can only *narrow* the
        result, so a custom role can never widen an API key beyond what it was
        issued for.
        """
        if self.membership_status in ("revoked", "expired"):
            return False
        if self.membership_status == "suspended" and not is_read_permission(permission):
            return False
        if not (has_permission(self.role, permission) or permission in self.custom_permissions):
            return False
        if self.scopes is None:
            return True
        return permission.value in self.scopes

    def describe_actor(self) -> str:
        if self.is_machine:
            return self.credential_name or self.auth_method
        return self.user.email


# ------------------------------------------------------------ current user ---

_SESSION_ENDED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Session ended",
    headers={"WWW-Authenticate": "Bearer"},
)


async def _membership_status(session: AsyncSession, user_id: uuid.UUID, tenant_id: uuid.UUID) -> str:
    """Active when no row exists. Revoked or expired denies the request."""
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError, ProgrammingError

    from app.db.models import OrganizationMembership, TenantMembership

    try:
        tenant = await session.get(Tenant, tenant_id)
        statuses: list[str] = []
        if tenant is not None and tenant.organization_id is not None:
            org_status = (
                await session.execute(
                    select(OrganizationMembership.status).where(
                        OrganizationMembership.organization_id == tenant.organization_id,
                        OrganizationMembership.user_id == user_id,
                    )
                )
            ).scalar_one_or_none()
            if org_status is not None:
                statuses.append(str(org_status))
        tenant_status = (
            await session.execute(
                select(TenantMembership.status).where(
                    TenantMembership.tenant_id == tenant_id,
                    TenantMembership.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if tenant_status is not None:
            statuses.append(str(tenant_status))
    except (OperationalError, ProgrammingError) as exc:
        # Membership is part of the authorization boundary. A database/schema
        # failure must not silently turn into an active membership.
        log.error(
            "auth.membership_check_unavailable",
            error_type=type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "membership_check_unavailable",
                "message": "Membership authorization is temporarily unavailable",
            },
        ) from exc
    if not statuses:
        return "active"
    if any(item in ("revoked", "expired") for item in statuses):
        return "revoked"
    if any(item == "suspended" for item in statuses):
        return "suspended"
    if any(item == "active" for item in statuses):
        return "active"
    return "revoked"


async def _apply_membership_gate(
    session: AsyncSession, request: Request, user_id: uuid.UUID, tenant_id: uuid.UUID
) -> None:
    status_name = await _membership_status(session, user_id, tenant_id)
    request.state.membership_status = status_name
    if status_name == "revoked":
        raise _forbidden("Membership is not active")


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    if credentials is None or not credentials.credentials:
        raise _UNAUTHENTICATED
    if (credentials.scheme or "").lower() != "bearer":
        raise _UNAUTHENTICATED

    presented = credentials.credentials

    # STEP 18: machine credentials travel in the same header as a JWT. The
    # shape of the value decides which authenticator runs, so a key is never
    # parsed as a JWT and a JWT is never looked up as a key.
    kind = tokens.split_prefix(
        presented, (settings.api_key_prefix, settings.service_account_prefix)
    )
    if kind:
        from app.auth.identity import api_keys
        from app.auth.identity.exceptions import IdentityError

        try:
            principal = await api_keys.authenticate_credential(session, presented)
        except IdentityError as exc:
            log.warning(
                "auth.machine_credential_rejected",
                reason=getattr(exc, "code", type(exc).__name__),
                path=request.url.path,
            )
            raise _UNAUTHENTICATED from None
        request.state.principal = principal
        request.state.user_id = str(principal.actor.id)
        request.state.actor_user_id = str(principal.actor.id)
        request.state.tenant_id = str(principal.tenant_id)
        request.state.environment_id = str(principal.environment_id) if principal.environment_id else None
        structlog.contextvars.bind_contextvars(
            tenant_id=str(principal.tenant_id),
            actor_user_id=str(principal.actor.id),
            actor_type=principal.kind.value,
            environment_id=str(principal.environment_id) if principal.environment_id else "",
            api_key_id=str(principal.api_key_id) if principal.api_key_id else "",
        )
        await _apply_membership_gate(session, request, principal.actor.id, principal.tenant_id)
        return principal.actor

    try:
        claims = decode_access_token(presented)
    except TokenError:
        raise _UNAUTHENTICATED from None

    user = await session.get(User, claims.user_id)
    if user is None or not user.is_active:
        raise _UNAUTHENTICATED

    # The tenant is re-read from the row, not taken from the token, so a
    # user moved between tenants cannot keep using an old token.
    if user.tenant_id != claims.tenant_id:
        log.warning("auth.tenant_claim_mismatch", user_id=str(user.id))
        raise _UNAUTHENTICATED

    # Deactivation, role change and refresh-reuse all bump this.
    if user.token_version != claims.token_version:
        raise _UNAUTHENTICATED

    # A token minted for a browser session dies with that session: "sign out
    # this device" and "sign out everywhere else" must not leave a valid access
    # token behind for the rest of its lifetime. Tokens minted without a session
    # (service-to-service callers, and every token issued before this feature)
    # carry no `sid` and skip the check, which is what keeps them working.
    if claims.session_id is not None:
        row = await session.get(UserSession, claims.session_id)
        if (
            row is None
            or row.user_id != user.id
            or row.tenant_id != user.tenant_id
            or not row.is_live(datetime.now(timezone.utc).replace(tzinfo=None))
        ):
            log.info(
                "auth.session_not_live",
                user_id=str(user.id),
                session_id=str(claims.session_id),
            )
            raise _SESSION_ENDED

    request.state.user_id = str(user.id)
    request.state.actor_user_id = str(user.id)
    request.state.tenant_id = str(user.tenant_id)
    structlog.contextvars.bind_contextvars(
        tenant_id=str(user.tenant_id),
        actor_user_id=str(user.id),
        actor_type="human",
    )
    # The UUID itself, not its text: ``TenantContext.session_id`` is typed as
    # uuid.UUID and every consumer compares or looks it up as one. Stringifying
    # here is how a "current session" marker silently stops matching.
    request.state.session_id = claims.session_id
    await _apply_membership_gate(session, request, user.id, user.tenant_id)
    return user


async def get_current_tenant(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> Tenant:
    tenant = await session.get(Tenant, user.tenant_id)
    if tenant is None or not tenant.is_active:
        raise _forbidden("Tenant is inactive")
    return tenant


async def _custom_role_grants(
    session: AsyncSession,
    tenant: Tenant,
    user: User,
    *,
    service_account_id: uuid.UUID | None = None,
) -> tuple[frozenset[Permission], tuple[str, ...]]:
    """Custom-role permissions for this subject (PART 16, P16-01).

    One cached read per tenant per ``custom_roles.CACHE_TTL_SECONDS``; a tenant
    with no custom roles pays nothing after the first request in the window. A
    write through ``/api/auth/custom-roles`` invalidates the entry in this
    process immediately, and every other worker picks it up when the entry
    expires — which is stated in the module docstring rather than hidden.
    """
    from app.auth import custom_roles as policy

    held, permissions = await policy.grants_for_user(
        session,
        tenant.id,
        user_id=user.id,
        service_account_id=service_account_id,
    )
    if not held:
        return frozenset(), ()
    return frozenset(permissions), tuple(role.name for role in held)


async def get_context(
    request: Request,
    user: User = Depends(get_current_user),
    tenant: Tenant = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_session),
) -> TenantContext:
    # Prompt 3 RLS is transaction-scoped and fail-closed. The authenticated
    # tenant is installed before a protected handler can touch tenant tables.
    from app.db.rls import set_tenant_context
    await set_tenant_context(session, tenant.id)
    membership_status = getattr(request.state, "membership_status", "active")
    principal: AuthenticatedPrincipal | None = getattr(request.state, "principal", None)
    custom_permissions: frozenset[Permission] = frozenset()
    custom_roles: tuple[str, ...] = ()
    if principal is None:
        custom_permissions, custom_roles = await _custom_role_grants(session, tenant, user)
    if principal is not None:
        environment_role = None
        if principal.environment_id is not None:
            from app.db.models import Environment
            from app.environments.membership import resolve as resolve_environment_membership

            environment = await session.get(Environment, principal.environment_id)
            if (
                environment is None
                or environment.tenant_id != tenant.id
                or environment.status != "active"
            ):
                raise _forbidden("Credential environment is not available")
            access = await resolve_environment_membership(
                session, user, environment, tenant
            )
            if not access.allowed or access.role is None:
                raise _forbidden("Credential has no access to its bound environment")
            environment_role = access.role
        custom_permissions, custom_roles = await _custom_role_grants(
            session, tenant, user, service_account_id=principal.service_account_id
        )
        return TenantContext(
            user=user,
            tenant=tenant,
            auth_method=principal.kind.value,
            scopes=principal.scopes,
            api_key_id=principal.api_key_id,
            service_account_id=principal.service_account_id,
            credential_name=principal.display_name,
            organization_id=getattr(tenant, "organization_id", None),
            environment_id=principal.environment_id,
            environment_role=environment_role,
            membership_status=membership_status,
            custom_permissions=custom_permissions,
            custom_roles=custom_roles,
        )
    return TenantContext(
        user=user,
        tenant=tenant,
        session_id=getattr(request.state, "session_id", None) or None,
        organization_id=getattr(tenant, "organization_id", None),
        membership_status=membership_status,
        custom_permissions=custom_permissions,
        custom_roles=custom_roles,
    )


async def get_optional_context(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    session: AsyncSession = Depends(get_session),
) -> TenantContext | None:
    """Authenticated context when a bearer is present, otherwise anonymous.

    A missing header is anonymous. A present but invalid header is still 401.
    """
    if credentials is None or not credentials.credentials:
        return None
    user = await get_current_user(request, credentials, session)
    tenant = await get_current_tenant(user, session)
    return await get_context(request, user, tenant, session)


async def get_identity_context(
    request: Request,
    ctx: TenantContext = Depends(get_context),
    session: AsyncSession = Depends(get_session),
) -> IdentityContext:
    """The richer context identity routes use: policy, session, factor state.

    Deliberately a *separate* dependency rather than extra fields on
    ``TenantContext``: adding two more queries to every request in the product
    to serve a handful of identity endpoints would be a tax on all of it.
    """
    from app.auth.identity.policies import AuthMethod

    try:
        method = AuthMethod(ctx.auth_method)
    except ValueError:
        method = AuthMethod.PASSWORD
    return await load_identity_context(
        session,
        user=ctx.user,
        tenant=ctx.tenant,
        session_id=ctx.session_id,
        auth_method=method,
        scopes=ctx.scopes,
        service_account_id=ctx.service_account_id,
        api_key_id=ctx.api_key_id,
    )


async def require_human_session(
    ctx: TenantContext = Depends(get_context),
) -> TenantContext:
    """Refuse machine credentials outright.

    Some things only a person may do: enroll a second factor, change a
    password, read another session's device list. A service account holding
    every scope still cannot pass this gate, because the check is on the
    principal's *kind*, not on a permission someone could grant by mistake.
    """
    if ctx.is_machine:
        raise _forbidden("This endpoint requires a signed-in user session")
    return ctx


# ------------------------------------------------------------- authorization ---

def require_permission(
    *permissions: Permission, require_all: bool = True
) -> Callable[..., Awaitable[TenantContext]]:
    """
    Dependency factory. Default is AND; pass require_all=False for OR.

    A denial is written to the audit log so repeated probing is visible.
    """
    async def _dependency(
        request: Request,
        ctx: TenantContext = Depends(get_context),
        session: AsyncSession = Depends(get_session),
    ) -> TenantContext:
        # Apply a per-principal distributed tier after authenticating the
        # tenant/key/session. The earlier middleware is IP-scoped; combining
        # both budgets makes proxy fan-out and API-key rotation less useful as
        # rate-limit bypasses.
        from app.core.rate_limit import allow_authenticated_request

        principal_id = str(ctx.api_key_id or ctx.service_account_id or ctx.user_id)
        if not await allow_authenticated_request(
            request,
            tenant_id=str(ctx.tenant_id),
            principal_id=principal_id,
        ):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"code": "rate_limited", "message": "Too many requests"},
                headers={"Retry-After": "60"},
            )

        # Role AND scope. A machine credential can only ever narrow its owner's
        # permissions, never widen them, because both halves must pass.
        checks = [ctx.can(p) for p in permissions]
        ok = all(checks) if require_all else any(checks)
        if not ok:
            missing = [
                p.value for p, granted in zip(permissions, checks) if not granted
            ]
            await record_audit(
                session, action=AuditAction.AUTHZ_DENIED, tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id, actor_email=ctx.user.email,
                ip_address=_client_ip(request),
                detail={
                    "missing": missing,
                    "path": request.url.path,
                    "auth_method": ctx.auth_method,
                    "principal": ctx.describe_actor(),
                },
            )
            raise _forbidden(f"Requires permission: {', '.join(missing)}")
        return ctx

    return _dependency


def require_role(*roles: UserRole) -> Callable[..., Awaitable[TenantContext]]:
    """Prefer require_permission. Use this only for genuinely role-shaped rules."""
    allowed = set(roles)

    async def _dependency(ctx: TenantContext = Depends(get_context)) -> TenantContext:
        if ctx.role not in allowed:
            raise _forbidden(
                f"Requires role: {', '.join(sorted(r.value for r in allowed))}"
            )
        return ctx

    return _dependency


def require_min_role(minimum: UserRole) -> Callable[..., Awaitable[TenantContext]]:
    threshold = role_level(minimum)

    async def _dependency(ctx: TenantContext = Depends(get_context)) -> TenantContext:
        if ctx.is_machine:
            # A machine credential carries scopes, not a role. Comparing a
            # synthetic role here would be a guess; refusing is the honest
            # answer, and every endpoint that needs a role has a permission
            # equivalent the credential can be granted instead.
            raise _forbidden("This endpoint requires a signed-in user session")
        if role_level(ctx.role) < threshold:
            raise _forbidden(f"Requires at least the {minimum.value} role")
        return ctx

    return _dependency


# ---------------------------------------------------------- tenant isolation ---

async def tenant_path_guard(
    tenant_id: uuid.UUID = Path(...),
    ctx: TenantContext = Depends(get_context),
) -> TenantContext:
    """
    For routes that keep `{tenant_id}` in the URL.

    Returns 404 rather than 403 on a mismatch: confirming that some other
    tenant id exists is itself an information leak.
    """
    if tenant_id != ctx.tenant_id:
        log.warning(
            "authz.cross_tenant_path_blocked",
            user_id=str(ctx.user_id), requested=str(tenant_id),
        )
        raise HTTPException(status_code=404, detail="Not found")
    return ctx


def scoped_permission(
    *permissions: Permission,
) -> Callable[..., Awaitable[TenantContext]]:
    """
    The combination used by almost every route: the path tenant must match the
    token tenant AND the caller must hold the permission.
    """
    permission_dep = require_permission(*permissions)

    async def _dependency(
        tenant_id: uuid.UUID = Path(...),
        ctx: TenantContext = Depends(permission_dep),
    ) -> TenantContext:
        if tenant_id != ctx.tenant_id:
            log.warning(
                "authz.cross_tenant_path_blocked",
                user_id=str(ctx.user_id), requested=str(tenant_id),
            )
            raise HTTPException(status_code=404, detail="Not found")
        return ctx

    return _dependency


async def get_owned(
    session: AsyncSession,
    model: Any,
    object_id: uuid.UUID,
    ctx: TenantContext,
    *,
    tenant_field: str = "tenant_id",
) -> Any:
    """
    Fetch a row by id and prove it belongs to the caller's tenant.

    Always 404 on both "missing" and "belongs to someone else", so object ids
    cannot be probed for existence across tenants.
    """
    obj = await session.get(model, object_id)
    if obj is None or getattr(obj, tenant_field, None) != ctx.tenant_id:
        raise HTTPException(status_code=404, detail="Not found")
    return obj


def tenant_filter(model: Any, ctx: TenantContext):
    """Mandatory WHERE clause for every list query."""
    return model.tenant_id == ctx.tenant_id


# ------------------------------------------------------------------ helpers ---

def _client_ip(request: Request) -> str:
    # Uvicorn's ProxyHeadersMiddleware rewrites request.client only when the
    # peer is in FORWARDED_ALLOW_IPS. Never trust a caller-supplied XFF value.
    from app.core.rate_limit import client_ip

    return client_ip(request)[:64]


async def get_platform_admin(
    ctx: TenantContext = Depends(get_context),
) -> TenantContext:
    """
    Guard for operator-only actions such as creating a whole new tenant.

    There is no platform-superuser concept yet, so this denies everyone and
    those endpoints are served by an out-of-band script instead. Documented as
    a known limitation rather than left as an open endpoint.
    """
    raise _forbidden("Platform administration is not available through this API")
