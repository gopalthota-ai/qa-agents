# PRD: Single sign-on (SSO) login

## Summary
Enterprise tenants must be able to log in through their identity provider (SAML 2.0 or OIDC) instead of a password.
Password login should remain available for tenants without SSO configured.

## Requirements
- Tenants with SSO enabled must authenticate only through the identity provider; password login must be rejected for them.
- A user must only ever receive a session for the tenant that owns their identity provider assertion.
- Sessions issued through SSO must expire within 8 hours and must be revocable by a tenant administrator.
- The login endpoint must respond within 300 ms at p95 for 500 concurrent logins.
- Every SSO login attempt (success or failure) must be logged with request id, tenant id and identity provider id.
- When the identity provider is unavailable the user should see an appropriate error quickly.
- Existing refresh and logout behaviour must keep working for SSO sessions.

## Out of scope
- SCIM user provisioning.
