-- Sahay server-side storage. Timestamps follow the current Hospital Twin contract (IST).

CREATE SCHEMA sahay_hospital;

CREATE SCHEMA sahay_journey;

CREATE ROLE sahay_hospital_runtime NOLOGIN;

CREATE ROLE sahay_journey_runtime NOLOGIN;

SET search_path TO sahay_hospital;

REVOKE ALL ON SCHEMA sahay_hospital FROM PUBLIC, anon, authenticated, service_role;

GRANT USAGE ON SCHEMA sahay_hospital TO sahay_hospital_runtime;

CREATE TABLE departments (
	id VARCHAR NOT NULL, 
	name VARCHAR NOT NULL, 
	floor VARCHAR NOT NULL, 
	phone_ext VARCHAR NOT NULL, 
	PRIMARY KEY (id)
);

ALTER TABLE departments ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON departments FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON departments TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON departments TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE patients (
	id VARCHAR NOT NULL, 
	given VARCHAR NOT NULL, 
	family VARCHAR NOT NULL, 
	gender VARCHAR NOT NULL, 
	birth_date DATE NOT NULL, 
	phone VARCHAR NOT NULL, 
	postal_code VARCHAR, 
	city VARCHAR, 
	language VARCHAR, 
	abha VARCHAR, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

CREATE INDEX ix_patients_birth_date ON patients (birth_date);

CREATE INDEX ix_patients_phone ON patients (phone);

ALTER TABLE patients ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON patients FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON patients TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON patients TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE invoices (
	id VARCHAR NOT NULL, 
	patient_id VARCHAR NOT NULL, 
	description VARCHAR NOT NULL, 
	amount_inr FLOAT NOT NULL, 
	status VARCHAR NOT NULL, 
	payer VARCHAR NOT NULL, 
	insurance_status VARCHAR NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(patient_id) REFERENCES patients (id)
);

CREATE INDEX ix_invoices_patient_created ON invoices (patient_id, created_at DESC, id DESC);

CREATE INDEX ix_invoices_patient_id ON invoices (patient_id);

ALTER TABLE invoices ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON invoices FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON invoices TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON invoices TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE practitioners (
	id VARCHAR NOT NULL, 
	given VARCHAR NOT NULL, 
	family VARCHAR NOT NULL, 
	gender VARCHAR NOT NULL, 
	department_id VARCHAR NOT NULL, 
	qualification VARCHAR NOT NULL, 
	languages VARCHAR NOT NULL, 
	opd_days VARCHAR NOT NULL, 
	opd_start VARCHAR NOT NULL, 
	opd_end VARCHAR NOT NULL, 
	slot_minutes INTEGER NOT NULL, 
	fee_inr INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(department_id) REFERENCES departments (id)
);

ALTER TABLE practitioners ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON practitioners FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON practitioners TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON practitioners TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE reports (
	id VARCHAR NOT NULL, 
	patient_id VARCHAR NOT NULL, 
	test_name VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	ordered_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	issued_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id), 
	FOREIGN KEY(patient_id) REFERENCES patients (id)
);

CREATE INDEX ix_reports_patient_id ON reports (patient_id);

CREATE INDEX ix_reports_patient_ordered ON reports (patient_id, ordered_at DESC, id DESC);

ALTER TABLE reports ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON reports FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON reports TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON reports TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE waitlist (
	id VARCHAR NOT NULL, 
	patient_id VARCHAR NOT NULL, 
	practitioner_id VARCHAR, 
	department_id VARCHAR, 
	date_from DATE NOT NULL, 
	date_to DATE NOT NULL, 
	status VARCHAR NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(patient_id) REFERENCES patients (id)
);

ALTER TABLE waitlist ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON waitlist FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON waitlist TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON waitlist TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE doctor_delays (
	practitioner_id VARCHAR NOT NULL, 
	date DATE NOT NULL, 
	minutes INTEGER NOT NULL, 
	PRIMARY KEY (practitioner_id, date), 
	FOREIGN KEY(practitioner_id) REFERENCES practitioners (id)
);

ALTER TABLE doctor_delays ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON doctor_delays FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON doctor_delays TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON doctor_delays TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE slots (
	id VARCHAR NOT NULL, 
	practitioner_id VARCHAR NOT NULL, 
	start TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	"end" TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	status VARCHAR NOT NULL, 
	hold_id VARCHAR, 
	hold_expires_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id), 
	FOREIGN KEY(practitioner_id) REFERENCES practitioners (id)
);

CREATE INDEX ix_slots_practitioner_id ON slots (practitioner_id);

CREATE INDEX ix_slots_start ON slots (start);

ALTER TABLE slots ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON slots FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON slots TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON slots TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE appointments (
	id VARCHAR NOT NULL, 
	patient_id VARCHAR NOT NULL, 
	practitioner_id VARCHAR NOT NULL, 
	slot_id VARCHAR, 
	start TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	"end" TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	status VARCHAR NOT NULL, 
	reason TEXT, 
	cancel_reason TEXT, 
	rescheduled_from TIMESTAMP WITHOUT TIME ZONE, 
	token INTEGER, 
	arrived_at TIMESTAMP WITHOUT TIME ZONE, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(patient_id) REFERENCES patients (id), 
	FOREIGN KEY(practitioner_id) REFERENCES practitioners (id), 
	FOREIGN KEY(slot_id) REFERENCES slots (id)
);

CREATE INDEX ix_appointments_patient_id ON appointments (patient_id);

CREATE INDEX ix_appointments_patient_start ON appointments (patient_id, start DESC, id DESC);

ALTER TABLE appointments ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON appointments FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON appointments TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON appointments TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE holds (
	id VARCHAR NOT NULL, 
	slot_id VARCHAR NOT NULL, 
	idempotency_key VARCHAR NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	expires_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	status VARCHAR NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(slot_id) REFERENCES slots (id), 
	UNIQUE (idempotency_key)
);

ALTER TABLE holds ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON holds FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON holds TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON holds TO sahay_hospital_runtime USING (true) WITH CHECK (true);

CREATE TABLE encounters (
	id VARCHAR NOT NULL, 
	patient_id VARCHAR NOT NULL, 
	appointment_id VARCHAR, 
	practitioner_id VARCHAR NOT NULL, 
	occurred_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	summary TEXT NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(patient_id) REFERENCES patients (id), 
	UNIQUE (appointment_id), 
	FOREIGN KEY(appointment_id) REFERENCES appointments (id), 
	FOREIGN KEY(practitioner_id) REFERENCES practitioners (id)
);

CREATE INDEX ix_encounters_patient_occurred ON encounters (patient_id, occurred_at DESC, id DESC);

ALTER TABLE encounters ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON encounters FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON encounters TO sahay_hospital_runtime;

CREATE POLICY runtime_access ON encounters TO sahay_hospital_runtime USING (true) WITH CHECK (true);

SET search_path TO sahay_journey;

REVOKE ALL ON SCHEMA sahay_journey FROM PUBLIC, anon, authenticated, service_role;

GRANT USAGE ON SCHEMA sahay_journey TO sahay_journey_runtime;

CREATE TABLE journey_events (
	id SERIAL NOT NULL, 
	journey_id VARCHAR NOT NULL, 
	seq INTEGER NOT NULL, 
	ts VARCHAR NOT NULL, 
	type VARCHAR NOT NULL, 
	actor VARCHAR NOT NULL, 
	payload TEXT NOT NULL, 
	prev_hash VARCHAR NOT NULL, 
	hash VARCHAR NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (journey_id, seq)
);

CREATE INDEX ix_journey_events_journey_id ON journey_events (journey_id);

ALTER TABLE journey_events ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON journey_events FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT ON journey_events TO sahay_journey_runtime;

CREATE POLICY runtime_read ON journey_events FOR SELECT TO sahay_journey_runtime USING (true);

CREATE POLICY runtime_append ON journey_events FOR INSERT TO sahay_journey_runtime WITH CHECK (true);

GRANT USAGE ON SEQUENCE journey_events_id_seq TO sahay_journey_runtime;

REVOKE ALL ON SEQUENCE journey_events_id_seq FROM PUBLIC, anon, authenticated, service_role;

CREATE TABLE journeys (
	id VARCHAR NOT NULL, 
	phone_hash VARCHAR, 
	patient_ref VARCHAR, 
	state VARCHAR NOT NULL, 
	urgency INTEGER NOT NULL, 
	escalated BOOLEAN NOT NULL, 
	context TEXT NOT NULL, 
	last_seq INTEGER NOT NULL, 
	last_hash VARCHAR NOT NULL, 
	opened_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	closed_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id)
);

CREATE INDEX ix_journeys_patient_ref ON journeys (patient_ref);

CREATE INDEX ix_journeys_phone_hash ON journeys (phone_hash);

ALTER TABLE journeys ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON journeys FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON journeys TO sahay_journey_runtime;

CREATE POLICY runtime_access ON journeys TO sahay_journey_runtime USING (true) WITH CHECK (true);

CREATE TABLE locks (
	key VARCHAR NOT NULL, 
	until TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	reason VARCHAR NOT NULL, 
	PRIMARY KEY (key)
);

ALTER TABLE locks ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON locks FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON locks TO sahay_journey_runtime;

CREATE POLICY runtime_access ON locks TO sahay_journey_runtime USING (true) WITH CHECK (true);

CREATE TABLE sessions (
	id VARCHAR NOT NULL, 
	journey_id VARCHAR NOT NULL, 
	phone_hash VARCHAR NOT NULL, 
	channel VARCHAR NOT NULL, 
	relation VARCHAR NOT NULL, 
	proxy_consent BOOLEAN NOT NULL, 
	level INTEGER NOT NULL, 
	patient_ref VARCHAR, 
	soft_candidates TEXT NOT NULL, 
	verify_failures INTEGER NOT NULL, 
	otp_hash VARCHAR, 
	otp_phone_hash VARCHAR, 
	otp_expires_at TIMESTAMP WITHOUT TIME ZONE, 
	otp_attempts INTEGER NOT NULL, 
	otps_sent INTEGER NOT NULL, 
	started_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	ended_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id)
);

CREATE INDEX ix_sessions_journey_id ON sessions (journey_id);

ALTER TABLE sessions ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON sessions FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON sessions TO sahay_journey_runtime;

CREATE POLICY runtime_access ON sessions TO sahay_journey_runtime USING (true) WITH CHECK (true);

CREATE TABLE tasks (
	id VARCHAR NOT NULL, 
	journey_id VARCHAR NOT NULL, 
	kind VARCHAR NOT NULL, 
	urgency INTEGER NOT NULL, 
	status VARCHAR NOT NULL, 
	reason TEXT NOT NULL, 
	data TEXT NOT NULL, 
	sla_due TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	resolved_at TIMESTAMP WITHOUT TIME ZONE, 
	resolved_by VARCHAR, 
	resolution TEXT, 
	PRIMARY KEY (id)
);

CREATE INDEX ix_tasks_journey_id ON tasks (journey_id);

ALTER TABLE tasks ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON tasks FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON tasks TO sahay_journey_runtime;

CREATE POLICY runtime_access ON tasks TO sahay_journey_runtime USING (true) WITH CHECK (true);

CREATE TABLE voice_calls (
	session_id VARCHAR NOT NULL, 
	room VARCHAR NOT NULL, 
	caller_identity VARCHAR NOT NULL, 
	caller_receipt_hash VARCHAR NOT NULL, 
	epoch INTEGER NOT NULL, 
	phase VARCHAR NOT NULL, 
	review BOOLEAN NOT NULL, 
	readback_epoch INTEGER, 
	readback_hold VARCHAR, 
	readback_expires TIMESTAMP WITHOUT TIME ZONE, 
	confirmed_hold VARCHAR, 
	write_status VARCHAR, 
	write_ref VARCHAR, 
	handoff VARCHAR NOT NULL, 
	staff_identity VARCHAR, 
	staff_name VARCHAR, 
	staff_receipt_hash VARCHAR, 
	caller_heard BOOLEAN NOT NULL, 
	staff_heard BOOLEAN NOT NULL, 
	PRIMARY KEY (session_id), 
	UNIQUE (room)
);

ALTER TABLE voice_calls ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON voice_calls FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON voice_calls TO sahay_journey_runtime;

CREATE POLICY runtime_access ON voice_calls TO sahay_journey_runtime USING (true) WITH CHECK (true);

CREATE OR REPLACE FUNCTION journey_events_append_only() RETURNS trigger AS $$
       BEGIN RAISE EXCEPTION 'journey_events is append-only'; END; $$ LANGUAGE plpgsql;

CREATE TRIGGER journey_events_append_only BEFORE UPDATE OR DELETE ON journey_events
       FOR EACH ROW EXECUTE FUNCTION journey_events_append_only();

CREATE TRIGGER journey_events_no_truncate BEFORE TRUNCATE ON journey_events
    FOR EACH STATEMENT EXECUTE FUNCTION journey_events_append_only();

REVOKE ALL ON FUNCTION journey_events_append_only() FROM PUBLIC, anon, authenticated, service_role;

RESET search_path;
