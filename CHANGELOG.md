# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]
- `GET/POST /members/<key>/welcome-email` — admin previews (GET: editable subject + plain-text body) and sends (POST) the getting-started welcome email (Hub login, docs, Slack invite, mailing list), CC support; a send marks the member invited to Slack and is audited as `Welcome Email`. `Email` gains `cc`. New settings: `MAAP_HUB_URL`, `MAAP_DOCS_URL`, `MAAP_SLACK_INVITE_URL`, `MAAP_MAILING_LIST_EMAIL`, `MAAP_WELCOME_EMAIL_CC`, `MAAP_SUPPORT_CONTACT_EMAIL`.

## [v5.2.0] - 2026-12-30
## Security
- #275: members and organizations authorization. A member's stored session
  is no longer returned to other users; role changes and organization
  create/edit/delete require an admin; expired JWTs are rejected.
- #277: expired JWTs are accepted for 15 days after expiry so workspaces
  keep working until the hub issues them a personal access token.
  Creating or revoking a personal access token requires an unexpired JWT.
- #279: jobs receive a system-issued token (prefix `job-`, 48-hour life,
  replaced daily) instead of the user's stored session. `/members/self`
  no longer returns `session_key`. The DPS machine token cannot change roles.

## Features
- #270: jobs accept `output_bucket` and `output_prefix`.
- #265: admin-triggered welcome email on member review.
- #263: S3 bucket existence is validated when adding or updating admin S3 access.
- #258: personal access tokens can be created with no expiration.
- Workspace paths for shared bucket paths; consolidated S3 policy statements.
- Credential placeholder for MAAP GitLab repository URLs.
- Token list returns `system_issued` and omits expired system tokens.

## Fixes and performance
- EDL token handling and error reporting.
- Keycloak credential caching, CMR connection pooling, gunicorn settings.
- hysds-io job type determination.

## Behavior changes for clients
- `GET /members/self` and `GET /members/{username}` no longer return
  `session_key` (only DPS workers receive one).
- JWTs more than 15 days past expiry return 401.
- Organization create, edit and delete return 403 for non-admins.

## [v5.0.1] - 2026-06-02
- [pull/238](https://github.com/MAAP-Project/maap-api-nasa/pull/238) - Upgrade to Python 3.10

## [v4.2.1] 
- [pull/151](https://github.com/MAAP-Project/maap-api-nasa/pull/151) - Include MAAP-PGT token in MAAP API profile endpoints

## [v4.2.0] - 2025-02-19
- [pull/147](https://github.com/MAAP-Project/maap-api-nasa/pull/147) - Removed the need for tracking environments.json

## [v4.1.0] - 2024-09-10
- [pull/131](https://github.com/MAAP-Project/maap-api-nasa/pull/131) - Added query params to job list endpoint 
- [pull/135](https://github.com/MAAP-Project/maap-api-nasa/pull/135) - User secret management 
- [pull/137](https://github.com/MAAP-Project/maap-api-nasa/pull/137) - Organizations & job queues management
- [pull/136](https://github.com/MAAP-Project/maap-api-nasa/pull/136) - Add support for DPS sandbox queue
- [pull/132](https://github.com/MAAP-Project/maap-api-nasa/pull/132) - Remove {username} param from DPS job list endpoint 

## [v4.0.0] - 2024-06-26
- [issues/111](https://github.com/MAAP-Project/maap-api-nasa/issues/111) - Implement github actions CICD and convert to poetry based build
- [pull/110](https://github.com/MAAP-Project/maap-api-nasa/pull/110) - Remove postgres from docker-compose
- [issues/112](https://github.com/MAAP-Project/maap-api-nasa/issues/112) - Update settings.py to load settings from OS Environment
- [pull/116](https://github.com/MAAP-Project/maap-api-nasa/pull/116) & [issues/909](https://github.com/MAAP-Project/Community/issues/909) - Add /config endpoint that can be used to configure maap-py
- [pull/122](https://github.com/MAAP-Project/maap-api-nasa/pull/122) - Bump lightweight jobs from v0.0.5 to v1.2.2


[unreleased]: https://github.com/MAAP-Project/maap-api-nasa/v4.0.0...HEAD
[v4.1.0]: https://github.com/MAAP-Project/maap-api-nasa/compare/v4.0.0...v4.1.0
[v4.0.0]: https://github.com/MAAP-Project/maap-api-nasa/compare/v3.1.5...v4.0.0
