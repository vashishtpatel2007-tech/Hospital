-- Provision the demo outbox with the schema. Runtime connections only read and append.
CREATE TABLE sahay_journey.demo_messages (
    journey_id text NOT NULL,
    appointment_id text NOT NULL,
    visit_at text NOT NULL,
    kind text NOT NULL,
    sent_at text NOT NULL,
    PRIMARY KEY (journey_id, appointment_id, visit_at, kind)
);

ALTER TABLE sahay_journey.demo_messages ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON sahay_journey.demo_messages FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT ON sahay_journey.demo_messages TO sahay_journey_runtime;

CREATE POLICY runtime_read ON sahay_journey.demo_messages
    FOR SELECT TO sahay_journey_runtime USING (true);

CREATE POLICY runtime_append ON sahay_journey.demo_messages
    FOR INSERT TO sahay_journey_runtime WITH CHECK (true);
