"""SQLite DDL schema for Character World & Horizons v2."""

from __future__ import annotations

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS persona_clock (
    persona_id TEXT PRIMARY KEY,
    state_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS life_events (
    event_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    cause_event_id TEXT NOT NULL DEFAULT '',
    fact_kind TEXT NOT NULL DEFAULT 'fiction',
    occurred_at REAL NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_life_events_persona ON life_events(persona_id, occurred_at DESC);

CREATE TABLE IF NOT EXISTS outreach_intents (
    intent_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    target_umo TEXT NOT NULL,
    topic TEXT NOT NULL,
    draft_text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    source_event_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_outreach_persona ON outreach_intents(persona_id, status, created_at DESC);

CREATE TABLE IF NOT EXISTS creative_projects (
    project_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    project_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_projects_persona ON creative_projects(persona_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS character_cards (
    card_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    card_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS worldbooks (
    book_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    book_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS world_maps (
    persona_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'virtual',
    revision INTEGER NOT NULL DEFAULT 1,
    map_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS weather_cache (
    persona_id TEXT PRIMARY KEY,
    settings_json TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS room_scenes (
    persona_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL DEFAULT 1,
    scene_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS horizon_sources (
    source_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    name TEXT NOT NULL,
    config_json TEXT NOT NULL,
    cursor_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    cooldown_until REAL NOT NULL DEFAULT 0,
    last_polled_at REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hsources_persona ON horizon_sources(persona_id);

CREATE TABLE IF NOT EXISTS horizon_candidates (
    candidate_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    creator TEXT NOT NULL,
    summary TEXT NOT NULL,
    url TEXT NOT NULL,
    full_text TEXT NOT NULL DEFAULT '',
    content_ready INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new',
    published_at REAL NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(persona_id, source_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_hcand_persona_status ON horizon_candidates(persona_id, status, published_at DESC);

CREATE TABLE IF NOT EXISTS horizon_books (
    book_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL DEFAULT 'ebook',
    status TEXT NOT NULL DEFAULT 'reading',
    chapter_index INTEGER NOT NULL DEFAULT 0,
    total_chapters INTEGER NOT NULL DEFAULT 0,
    continuity_json TEXT NOT NULL DEFAULT '{}',
    chapters_json TEXT NOT NULL DEFAULT '[]',
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hbooks_persona ON horizon_books(persona_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS reading_notes (
    note_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL,
    title TEXT NOT NULL,
    creator TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL,
    reflection TEXT NOT NULL,
    watch_mode TEXT NOT NULL DEFAULT 'metadata_only',
    review_state TEXT NOT NULL DEFAULT 'approved',
    review_reason TEXT NOT NULL DEFAULT '',
    fact_kind TEXT NOT NULL DEFAULT 'external_media',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rnotes_persona ON reading_notes(persona_id, review_state, created_at DESC);

CREATE TABLE IF NOT EXISTS staged_interests (
    interest_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    summary TEXT NOT NULL,
    heat_score REAL NOT NULL DEFAULT 1.0,
    last_reinforced_at REAL NOT NULL,
    UNIQUE(persona_id, topic)
);

CREATE TABLE IF NOT EXISTS discussion_topics (
    topic_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    group_id TEXT NOT NULL DEFAULT '',
    note_id TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL,
    question TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_disc_persona_group ON discussion_topics(persona_id, group_id, status, created_at DESC);
"""

SCHEMA_V2_SQL = """
CREATE TABLE IF NOT EXISTS postcards (
    postcard_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    shot TEXT NOT NULL DEFAULT 'auto',
    caption TEXT NOT NULL DEFAULT '',
    renderer TEXT NOT NULL DEFAULT 'svg_fallback',
    mime TEXT NOT NULL DEFAULT 'image/png',
    data_url TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_postcards_persona ON postcards(persona_id, created_at DESC);
"""

SCHEMA_V3_SQL = """
CREATE TABLE IF NOT EXISTS world_config (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""

SCHEMA_V4_SQL = """
CREATE TABLE IF NOT EXISTS world_residents (
    resident_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    card_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    profile_json TEXT NOT NULL DEFAULT '{}',
    state_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_residents_persona ON world_residents(persona_id, enabled DESC, name ASC);

CREATE TABLE IF NOT EXISTS world_invitations (
    invitation_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    host TEXT NOT NULL DEFAULT '',
    guest TEXT NOT NULL DEFAULT '',
    place_id TEXT NOT NULL DEFAULT '',
    scheduled_at REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL DEFAULT 0,
    ends_at REAL NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invitations_persona ON world_invitations(persona_id, scheduled_at DESC);

CREATE TABLE IF NOT EXISTS world_visitor_policy (
    persona_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'auto',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS world_ecology (
    persona_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL DEFAULT 1,
    state_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS world_activity_feed (
    entry_id TEXT PRIMARY KEY,
    persona_id TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'receipt',
    category TEXT NOT NULL DEFAULT 'admin',
    kind TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_activity_persona_cat ON world_activity_feed(persona_id, category, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_activity_persona_time ON world_activity_feed(persona_id, occurred_at DESC);

CREATE TABLE IF NOT EXISTS world_keepsakes (
    persona_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL DEFAULT 1,
    slots_json TEXT NOT NULL DEFAULT '{}',
    archive_json TEXT NOT NULL DEFAULT '[]',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS world_avatar_models (
    model_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'builtin',
    meta_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS world_avatar_selection (
    persona_id TEXT PRIMARY KEY,
    model_id TEXT NOT NULL DEFAULT 'builtin',
    texture_index INTEGER NOT NULL DEFAULT 0,
    home_room_id TEXT NOT NULL DEFAULT '',
    garden_room_id TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
"""


SCHEMA_V5_SQL = """
CREATE TABLE IF NOT EXISTS horizon_receipts (
    persona_id TEXT NOT NULL,
    log_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    operation TEXT NOT NULL,
    note_id TEXT NOT NULL,
    PRIMARY KEY (persona_id, log_id)
);
"""
