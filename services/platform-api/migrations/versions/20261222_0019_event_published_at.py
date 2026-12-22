"""Remember when an event was first published: a cancelled draft is not public.

Revision ID: 0019
Revises: 0018
"""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("events", sa.Column("published_at", sa.DateTime(timezone=True)), schema="events")
    # Published directly (audited), by the series job (only the message is left), or
    # answered by somebody, which is possible only after publication.
    op.execute(
        """
        UPDATE events.events e SET published_at = coalesce(
            (SELECT min(a.created_at) FROM audit.audit_events a
             WHERE a.organization_id = e.organization_id AND a.entity_type = 'event'
               AND a.entity_id = e.id::text AND a.action = 'event.publish'),
            (SELECT min(o.created_at) FROM integration.outbox_events o
             WHERE o.organization_id = e.organization_id
               AND o.event_type = 'events.event_published'
               AND o.payload ->> 'event_id' = e.id::text),
            (SELECT min(p.responded_at) FROM events.event_participants p
             WHERE p.event_id = e.id AND p.rsvp_status <> 'CANCELLED'),
            CASE WHEN e.status IN ('SCHEDULED', 'ACTIVE', 'COMPLETED') THEN e.updated_at END)
        """
    )


def downgrade() -> None:
    op.drop_column("events", "published_at", schema="events")
