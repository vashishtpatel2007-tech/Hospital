# Sahay database and hospital knowledge

The Hospital Twin and Journey Engine use separate private PostgreSQL schemas. The Twin owns patient identity, departments, practitioners, appointments, slot holds, waitlists, completed encounters, report status, and invoices. The Journey Engine owns call sessions, verification, booking state, handoffs, staff tasks, simulated reminders, and the append-only audit chain.

## Supabase deployment

Apply the versioned SQL under `supabase/migrations/` to the dedicated Sahay project. The migration creates the schemas, foreign keys, lookup indexes, and restricted runtime privileges. It makes no changes to `public` or to tables from other projects. The database rejects changes to existing audit events. The two runtime roles cannot use each other's schema, and the browser API roles cannot use either schema.

Use the project's Connect panel to get the direct or session-pooler connection details. Provision two PostgreSQL logins with unique passwords. Grant one login membership in `sahay_hospital_runtime` and grant the other membership in `sahay_journey_runtime`. The Supabase Data API keys serve a different purpose and are unnecessary for this connection.

Set these values in the backend's private environment:

```dotenv
SAHAY_MANAGED_POSTGRES=1
TWIN_DB_URL=postgresql://<hospital-login-and-connection-details>?sslmode=verify-full&sslrootcert=<encoded-path-to-supabase-ca>
JOURNEY_DB_URL=postgresql://<journey-login-and-connection-details>?sslmode=verify-full&sslrootcert=<encoded-path-to-supabase-ca>
SAHAY_TWIN_SERVICE_KEY=<separate-generated-shared-service-secret>
```

Use the direct connection or the session pooler. The backend uses a per-connection PostgreSQL search path. With Supabase's shared session pooler the login name includes the project reference. Download the CA certificate through the project's SSL configuration. Keep the Twin and Journey APIs on the backend network. Keep the service secret, staff secret and Postgres URLs off the browser. Keep the phone hash salt stable across restarts.

On an empty **demo** database, `.venv/bin/python -m twin.seed` explicitly inserts the fictional Sunrise hospital records. Re-running it preserves existing data. Managed startup checks for the migrated schema and the Twin's reset endpoint is disabled. `make console` uses those database settings when managed mode is enabled. The console's OTP delivery is simulated and suitable for synthetic rehearsals. Actual patient data needs an authorized HIS feed, real OTP delivery, and individual staff authentication before a real hospital rollout.

## Retrieving records

- Caller ID lookup uses indexed normalized phone numbers. Identity verification restricts database candidates by date of birth, or birth year plus PIN, before comparing names. Similar names still go through the existing ambiguity checks.
- `get_visit_history` requires strong verification for the patient themselves. It supplies dates, doctors, and departments for completed visits. Report and bill access retain the separate OTP and proxy checks.
- `GET /console/api/staff/sessions/{session}/patient-history?limit=10&offset=0` requires the configured staff key and an active session linked to a verified patient. It returns the profile, appointments, completed encounters, report statuses, and invoices. It adds a staff access event to the audit chain. The per-category lists support bounded paging and expose `has_more`.

## Updating grounded answers

Edit `knowledge/hospital_policies.yaml`. It holds publicly approved answer wording in English, Hinglish, Hindi, and Kannada, with stable policy IDs and question aliases. The default content is synthetic hospital policy. A deployment can select its own file with `SAHAY_POLICY_FILE`.

Add approved wording and aliases for each topic together. Both voice and chat read the same current file. A matching turn speaks the approved wording and records the policy ID and content revision. The console reads the same file. Invalid content does not become a source for answers. Test-specific preparation still routes to the desk when the caller asks about it.

Doctor directory, slots, and patient records are read directly from the hospital database. The policy file holds public information only.
