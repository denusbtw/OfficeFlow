# n8n licensing: what it allows and what needs checking

Status: reviewed 2026-12-12 against the public n8n documentation. Not legal advice.
Have counsel review it before a commercial launch.

## Facts

- n8n source is published under the **Sustainable Use License** (SUL 1.0) plus the
  n8n Enterprise License for `.ee.` files. Neither is an OSI open-source licence;
  n8n calls the model "fair-code".
- SUL allows use, modification and redistribution **for internal business
  purposes**, or non-commercially, or free of charge for personal use.
- It does not allow offering n8n itself to others as a commercial product or service.
  Hosting n8n for customers or white-labelling it needs a separate commercial
  agreement. n8n sells one as "Embed".
- Enterprise features (SSO, environments, external secrets, log streaming, etc.)
  need a paid licence key.

## What that means for OfficeFlow

| Deployment | Assessment |
|---|---|
| A company self-hosts OfficeFlow + n8n for its own staff | Internal business use: allowed under SUL. |
| OfficeFlow source distributed as open source, n8n pulled as an image | OfficeFlow's own code can carry any licence. The n8n image stays under SUL; users accept SUL themselves. Do not call the bundle "fully open source". |
| OfficeFlow sold as multi-tenant SaaS, n8n runs integrations for customers but they never see or configure it | Grey zone. It depends on whether n8n is "offered to others" as a service. Get written clarification or an Embed licence from n8n before launch. |
| Customers build or edit their own workflows in an n8n UI exposed by OfficeFlow | Commercial embedding: needs an n8n Embed or commercial licence. |

## How the code limits the dependency

- Workflows talk to OfficeFlow only through public contracts: signed webhooks
  (Standard Webhooks, ADR-0010) and the REST API with scoped API tokens
  (ADR-0011). No database access.
- Business rules live in the platform. Workflows only move data and notify.
- Replacing n8n with another runtime (Temporal, Windmill, Activepieces under
  MIT, or plain workers) means re-implementing five small flows against the same
  contracts. The platform does not change.
- n8n runs as an optional compose profile (`automation`), so OfficeFlow works without it.

Sources: n8n docs, "Sustainable Use License" and "License FAQ"
(docs.n8n.io/n8n-community-license/); SPDX `SUL-1.0`.
