CREATE TABLE audit_events (
    id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    request_id UUID NOT NULL,
    correlation_id UUID NOT NULL,
    conversation_id UUID,
    actor_id UUID NOT NULL,
    source VARCHAR(12) NOT NULL,
    tool VARCHAR(64) NOT NULL,
    operation_id UUID,
    appointment_id UUID,
    version INTEGER,
    status VARCHAR(16) NOT NULL,
    error_code VARCHAR(64),
    duration_ms INTEGER NOT NULL,
    changes JSONB NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX events_by_appointment ON audit_events (appointment_id, version);

CREATE INDEX events_by_trace ON audit_events (correlation_id);

CREATE TABLE users (
    id UUID NOT NULL,
    name VARCHAR(80) NOT NULL,
    timezone VARCHAR(64) NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE appointments (
    id UUID NOT NULL,
    organizer_id UUID NOT NULL,
    title VARCHAR(160) NOT NULL,
    start_at TIMESTAMP WITH TIME ZONE NOT NULL,
    end_at TIMESTAMP WITH TIME ZONE NOT NULL,
    timezone VARCHAR(64) NOT NULL,
    status VARCHAR(16) DEFAULT 'scheduled' NOT NULL,
    version INTEGER DEFAULT '1' NOT NULL,
    PRIMARY KEY (id),
    CHECK (status IN ('scheduled', 'cancelled')),
    CHECK (version >= 1 AND length(btrim(title)) >= 1),
    CHECK (end_at - start_at BETWEEN interval '5 minutes' AND interval '8 hours'),
    UNIQUE (id, start_at, end_at),
    FOREIGN KEY(organizer_id) REFERENCES users (id)
);

CREATE INDEX appointments_by_start ON appointments (start_at, id);

CREATE TABLE operations (
    actor_id UUID NOT NULL,
    operation_id UUID NOT NULL,
    tool VARCHAR(64) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    result JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (actor_id, operation_id),
    FOREIGN KEY(actor_id) REFERENCES users (id)
);

CREATE TABLE appointment_members (
    appointment_id UUID NOT NULL,
    user_id UUID NOT NULL,
    role VARCHAR(16) NOT NULL,
    PRIMARY KEY (appointment_id, user_id),
    CHECK (role IN ('organizer', 'required', 'optional')),
    FOREIGN KEY(appointment_id) REFERENCES appointments (id),
    FOREIGN KEY(user_id) REFERENCES users (id)
);

CREATE INDEX members_by_user ON appointment_members (user_id, appointment_id);

CREATE UNIQUE INDEX one_organizer ON appointment_members (appointment_id) WHERE role='organizer';

CREATE TABLE participant_slots (
    appointment_id UUID NOT NULL,
    user_id UUID NOT NULL,
    start_at TIMESTAMP WITH TIME ZONE NOT NULL,
    end_at TIMESTAMP WITH TIME ZONE NOT NULL,
    period TSTZRANGE GENERATED ALWAYS AS (tstzrange(start_at, end_at, '[)')) STORED,
    PRIMARY KEY (appointment_id, user_id),
    FOREIGN KEY(appointment_id, user_id) REFERENCES appointment_members (appointment_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY(appointment_id, start_at, end_at) REFERENCES appointments (id, start_at, end_at) ON UPDATE CASCADE,
    CONSTRAINT prevent_double_booking EXCLUDE USING gist (user_id WITH =, period WITH &&)
);

CREATE TABLE conversations (
    id UUID NOT NULL,
    actor_id UUID NOT NULL,
    timezone VARCHAR(64) NOT NULL,
    state JSONB NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    lease_until TIMESTAMP WITH TIME ZONE,
    active_turn UUID,
    PRIMARY KEY (id)
);

CREATE INDEX ix_conversations_expires_at ON conversations (expires_at);

CREATE TABLE turns (
    id UUID NOT NULL,
    conversation_id UUID NOT NULL,
    request_id UUID NOT NULL,
    correlation_id UUID NOT NULL,
    message TEXT NOT NULL,
    reply TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    status VARCHAR(16) NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
);

CREATE INDEX turns_by_conversation ON turns (conversation_id, created_at);

CREATE TABLE tool_runs (
    turn_id UUID NOT NULL,
    step INTEGER NOT NULL,
    event JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    PRIMARY KEY (turn_id, step),
    FOREIGN KEY(turn_id) REFERENCES turns (id) ON DELETE CASCADE
);

INSERT INTO users (id, name, timezone) VALUES
    ('2401c1cf-e879-5e2d-bff3-e69d53c59fd7', 'Alice', 'Asia/Kolkata'),
    ('39a8d8c8-40af-51d9-89bf-e89628d9d983', 'Rahul', 'Asia/Kolkata'),
    ('c3ef8ce4-4a16-5957-a0d1-d1dca71558b0', 'Priya', 'Asia/Kolkata'),
    ('9fcfdff7-30a9-5e28-b5ce-3c74aa7801d4', 'Sam', 'Asia/Kolkata');
