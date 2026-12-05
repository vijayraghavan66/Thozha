# Revenue Mode: marketplace integration research

Reviewed on **5 December 2026**. This document separates official documentation
from implementation choices and acceptance work. No marketplace account was
connected, no live opportunity query was sent, and no proposal, message, contract,
payment, or account setting was changed during this review.

## Recommended first route

Use the existing direct/manual business workflow for the initial Python bug-fix
service. An owner may separately opt into the narrow Upwork reader described
below after obtaining the correct application approval and credentials. Its
results are transient source material; they do not enter Revenue opportunities,
automatic scoring, proposal generation, agent context, or memory.

| Channel | Verified capability / current gate | Thozha decision |
| --- | --- | --- |
| Upwork GraphQL API | Official job-search schema and permission documented [1] | Implement one explicit owner search; default disabled |
| Upwork MCP in a supported local agent | Official OAuth connection and job-search capability [2] | Possible separate owner setup; no connector integration implemented here |
| Upwork MCP in a custom hosted agent | Custom hosted callback registration currently unavailable [2] | Unsupported; no callback workaround |
| Freelancer API | Official developer platform and OAuth SDK exist [7,8] | Defer adapter until current scopes, limits, and data policy are established |
| Fiverr | Order-management guidance restricts data extraction [10] | No scraper or unofficial connector |
| Direct customer work | Owner supplies an authorized brief and commercial evidence | Initial supported Revenue workflow; no prospect harvesting or unsolicited send |

These are engineering choices for this implementation, not predictions of income
or representations that a platform has approved Thozha.

## Upwork: documented read-only API contract

[Official GraphQL documentation][1] specifies `POST https://api.upwork.com/graphql`
and the developer permission **Read marketplace Job Postings**. Use OAuth Bearer
authentication. The documented search is `marketplaceJobPostingsSearch`, with a
`MarketplaceJobPostingsSearchFilter`. Its context is forced to `USER_JOBS_SEARCH`.
The documented example includes `searchExpression_eq` and
`pagination_eq: {after: "0", first: 5}`. The adapter uses this reduced selection:

```graphql
query ThozhaSearch($filter: MarketplaceJobPostingsSearchFilter) {
  marketplaceJobPostingsSearch(marketPlaceJobFilter: $filter,
    searchType: USER_JOBS_SEARCH, sortAttributes: [{field: RECENCY}]) {
    edges { node { id title description ciphertext amount { displayValue currency } } }
  }
}
```

The owner supplies the expression; the UI must disclose the fixed newest-first
order. There is no model-authored query, subsequent page, or autonomous selection.
This schema was checked against published documentation, not an authenticated
response. The API documentation currently advertises 300 requests/minute/IP; the
application's own limit is much lower. [1]

An approved API application must describe its actual intended use. Permission is
not supplied by a browser session, a copied official-client token, or a profile
checkbox. Upwork's automation guidance distinguishes approved API access from
unapproved website automation and warns that API credentials do not authorize
other use cases. [3]

GraphQL can return an error object with HTTP 200. The reader refuses responses
containing GraphQL errors instead of presenting partial or failed data as a
successful search. [4]

The OAuth documentation says access tokens last 24 hours and refresh tokens two
weeks since use, while the Help Center currently gives conflicting access-token
expiry wording. This discrepancy is unresolved. The implementation requires the
actual token's known expiration and performs no automatic refresh. It never
assumes indefinite authentication. [1,5]

## Upwork MCP: official, but a distinct integration

The official MCP endpoint is `https://mcp.upwork.com/mcp`; it uses OAuth 2.1 and
dynamic client registration, not an API key. Upwork's page was last updated
20 November 2026. It describes job search using the user's criteria and support
for local OAuth-capable MCP clients. Its FAQ says custom agents hosted on a
server/website cannot currently register the required callback URL; Support
cannot allowlist such callbacks at present. [2]

The MCP page describes a confirmation flow for proposal and other draft writes;
binding financial actions complete on Upwork. Standard platform fees and Connects
still apply. A separate official support article instructs users to inspect
proposals and Connects after a failed confirmation rather than assume success or
repeatedly resubmit. Thozha's internal review approval is not that platform's
submission confirmation. [2,6]

Current MCP limits are **per account**, across connected agents, with all three
windows applying simultaneously. [11]

| MCP category | Per minute | Per hour | Per day |
| --- | ---: | ---: | ---: |
| Search/discovery | 15 | 150 | 750 |
| Profile reads | 5 | 75 | 250 |
| Other reads | 20 | 250 | 750 |
| Jobs/proposals/offers/invitations | 20 | 60 | 150 |
| Other changes | 4 | 15 | 40 |

Daily windows start at 00:00 UTC. Each result page counts as a request, and failed
requests can count. Upwork advises against polling every few minutes. Treat rate
errors as a wait condition and do not distribute requests across credentials or
clients to bypass the account limit. These MCP limits are not the GraphQL
endpoint's published IP rate. [11]

## Current API & MCP policy implications

The current official [API & MCP terms PDF][12], version identifier
`6aee3ae4b081bf43cecf8f43`, was independently read. Its text does not show an
effective-date label, so this document does not invent one.

* Sections 4 and 5.9 permit specific user-directed retrieval; agent-determined
  ranking, scoring, recommendations, or consequential selection are restricted.
* Sections 5.2–5.3 prohibit interface/browser/OCR extraction and unlicensed model
  training, retrieval augmentation, evaluation, or improvement using platform
  content; user-authored content has a stated exception.
* Sections 5.8 and 9.7 restrict agent contract/payment actions and require
  applicable AI-origin disclosure.
* Section 8.3 limits ordinary performance caches to 24 hours, without timer-only
  refresh. Section 8.5 adds consent/transparency obligations for longer user-data
  storage.
* Section 8.6 limits AI-system MCP/event retention to the immediate task and at
  most 30 days absent written consent; it forbids adding outputs to AI knowledge
  bases. Separate non-AI copies remain purpose-limited; owner-authored notes have
  an exception.
* Sections 8.7–8.8 require deletion and limit audit/backup retention to legal need.

**Implementation decision:** keep Upwork reads outside the durable Revenue ledger
and agent execution path. This intentionally avoids treating a generic CRM or
AI-memory default as an approved retention policy. Owner review remains necessary
before a broader provider integration is designed.

## Narrow reader implementation and setup

Implementation: `openjarvis/src/openjarvis/revenue/providers.py`.
Tests: `openjarvis/tests/test_revenue_providers.py`.

The integration is disabled without a private owner profile. The configured path
comes from server-owned `THOZHA_REVENUE_UPWORK_PROFILE`, never a request parameter.
Only credentials issued for the owner's own approved application belong in this
file. The loader enforces the existing `security.private_files` boundary: a local,
owner-private regular file, without symlink/hardlink aliases; Windows uses its
native private-file checks. Do not place the file in a repository, request body,
dashboard response, log, or model context.

This intentionally disabled template is not a working credential:

```json
{
  "version": 1,
  "provider": "upwork_graphql",
  "enabled": false,
  "owner_actor": "device:REPLACE_WITH_YOUR_32_HEX_DEVICE_ID",
  "approved_use": "owner_directed_job_search",
  "application_use_approved": false,
  "permissions": ["Read marketplace Job Postings"],
  "policy_review_confirmed": false,
  "policy_version": "6aee3ae4b081bf43cecf8f43",
  "access_token": "REPLACE_WITH_OWNER_ISSUED_ACCESS_TOKEN",
  "access_token_expires_at": "REPLACE_WITH_ACTUAL_OAUTH_EXPIRY"
}
```

`application_use_approved` and `policy_review_confirmed` are operator assertions.
They are not a remote approval check, and configuring the file is not proof of
runtime authentication. Review the applicable current policy and permission
grant before changing those fields. Unrecognized fields, disabled profiles,
another device's profile, incorrect policy version, insecure files, malformed
tokens, and expired tokens fail before any request.

The trusted server entrypoint is:

```python
result = await search_upwork_jobs(
    profile_path=configured_private_path,
    owner_actor=authenticated_device_actor,
    search_expression=explicit_owner_expression,
    owner_initiated=True,
)
```

The route must establish the authenticated owner and a contemporaneous explicit
search action. The adapter cannot prove human intent from a Boolean or string;
do not expose it to automatic model tools, the scheduler, or queued job discovery.
The endpoint contract is an owner POST at
`/revenue/providers/upwork/search`, with `owner_directed: true`,
`search_expression`, and the normal authenticated device fields. Root integration
is responsible for the ordinary Android/Web authentication boundaries.

Reader behavior:

* Fixed HTTPS host/path and query; OAuth stays in the request header. TLS
  verification remains enabled. Ambient proxy variables and redirects are off.
* One result page, at most five jobs, and a 256 KiB response cap. The whole request
  has a 20-second deadline; compressed/non-JSON responses are refused.
* Results contain only requested fields, attribution, time, expression and order.
  Monetary `displayValue` is source text, not verified earnings or converted INR.
* There is no database write, response cache, memory ingestion, model invocation,
  autonomous score, proposal, message, token refresh, or automatic retry.
* A thread-safe process-local owner gate permits at most one request/minute.
  Concurrent requests share the gate. A 429 extends its cooldown using valid
  `Retry-After`; absent or malformed advice creates a one-hour local cooldown.
  This gate does not observe other clients and resets on process restart.
* Errors expose fixed reason codes and optional wait seconds. Upstream bodies,
  credentials, and private configuration paths do not become API error details.

The caller should send `Cache-Control: no-store`, render results as untrusted
plain text, and avoid analytics/request-body persistence for this route. It must
not relabel a returned source field as a verified contract, payment, suitability
score, or customer authorization.

## Other channels

**Freelancer.** The official developer site advertises an API and sandbox, and its
official Python SDK requires OAuth2 and includes project-search examples. [7,8]
Its API terms prohibit exceeding limits, out-of-scope access, and competing or
resyndicating API services; its User Agreement also restricts combining listings
with other websites without written permission. [9,13] Current endpoint scopes,
numerical quotas, and retention policy were not fully retrievable here. Old
SDK issue examples are not a substitute for current production permission.
No Freelancer adapter is enabled by this work.

**Fiverr.** Official order guidance says new clients initiate contact; eligible
briefs/custom offers are part of Fiverr's own workflow. It warns that automated
or manual extraction, including pulling order/chat/file data into another tool,
can violate its terms, and requires platform communication/payments. [10]
No official general-purpose seller-search API was established in this review.
Do not replace that missing integration with browser automation.

**Direct customers.** Our proposed initial route is owner-entered authorized
briefs, scoped quotes, explicit customer acceptance evidence, reproducible work,
and owner-reviewed delivery. This is a workflow recommendation, not a claim
that a platform provided permission or that any customer/revenue exists.

## Evidence and remaining acceptance

Focused offline provider tests cover exact schema/endpoint/variables, private
profile gates, no transport before authorization, foreign owner refusal, token
redaction, malformed/oversized/empty responses, HTTP-200 GraphQL errors,
redirect/proxy controls, timeout cancellation, shared concurrent rate limits,
and 429 cooldown. The fixtures are explicitly synthetic and use injected
transports; they are not stored as real business events.

Reproduce without network:

```bash
PYTHONPATH=jarvis-link/host/src:openjarvis/src openjarvis/.venv/bin/python \
  scripts/cloud/offline_backend.py -- openjarvis/.venv/bin/python -m pytest -q \
  openjarvis/tests/test_revenue_providers.py
```

Before claiming live acceptance, an owner must provision a legitimately approved
application, perform one explicit search with its real token, verify the scope,
fields and visibility against their account, and confirm that browser/mobile
results and telemetry do not persist provider content. Invalid credentials must
remain an authentication failure. This review performed none of those live steps.

## Official sources

[1]: https://www.upwork.com/developer/documentation/graphql/api/docs/index.html
[2]: https://www.upwork.com/ai/mcp
[3]: https://support.upwork.com/hc/en-us/articles/43342677368467-Use-bots-and-other-automation-properly
[4]: https://support.upwork.com/hc/en-us/articles/115015857627-API-error-handling
[5]: https://support.upwork.com/hc/en-us/articles/115015933448-API-authentication-and-security
[6]: https://support.upwork.com/hc/en-us/articles/55446516654611-How-to-use-Upwork-with-AI-agents-through-MCP
[7]: https://developers.freelancer.com/
[8]: https://github.com/freelancer/freelancer-sdk-python
[9]: https://www.freelancer.com/about/apiterms
[10]: https://help.fiverr.com/hc/en-us/articles/360010639617-A-freelancer-s-guide-to-the-Fiverr-order-process
[11]: https://support.upwork.com/hc/en-us/articles/56577997707923-Rate-limits-for-Upwork-MCP
[12]: https://upwork.pactsafe.io/versions/6aee3ae4b081bf43cecf8f43.pdf
[13]: https://www.freelancer.com/about/terms

Primary references only. Where direct documentation retrieval was unavailable,
the documented limitation is retained instead of inventing a scope or permission.
