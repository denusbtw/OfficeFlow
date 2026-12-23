# Release blockers

## Internal

- The real evaluation failed kr-09, kr-22, kr-30, ap-01. The CLI requires every case to pass. Missed aggregate thresholds: none.
- QA cases qa-03 and qa-04 passed. In kr-09 and kr-30 retrieval found the intended source but the model declined to answer. In kr-22 the response spelled out multi-factor authentication and omitted the required acronym. In ap-01 it attributed the manager's approval limit to Finance. Treat generated policy answers as advisory. Platform authorization and confirmation remain mandatory.
- At 100 clients the resource and booking p95 values exceeded the 4 s limit. Repeat under isolated load before capacity planning.
- Mobile events require horizontal scrolling. Manual accessibility and broader device coverage remain open.
- The quality and defect matrices retain incomplete checks, including P0/P1 items. A missing verification record does not establish a reproducible defect.

## External

Repository licensing requires an owner decision. External delivery requires authorized Google Calendar, SMTP and Telegram environments. No jurisdiction-specific tax sign-off, independent security review, organizational pilot or live Kubernetes rollout is established. Synthetic mail, controlled providers and Helm validation cannot establish those results.
