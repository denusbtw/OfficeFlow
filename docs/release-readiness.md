# OfficeFlow 1.0 release status

The release branch is under verification. A passing local suite does not establish production readiness.
The [release evidence directory](../audit/final-release/) separates historical results from new execution.
The recovered closure tables are prior claims pending item-level verification.

## Deployment

The [startup commands](../README.md#run-locally) use loopback ports. The API and worker both validate
the Telegram Mini App URL. Set it to an HTTPS endpoint or leave it empty when Telegram is disabled.
Changing the published API port does not change internal service addresses.

## Remaining release gates

Full real-model evaluation, live workflow delivery, independent review, criterion-level evidence,
owner licensing, jurisdiction-specific tax review, production integrations and operating conditions
must be assessed separately. See [licensing decision](licensing-decision.md).
