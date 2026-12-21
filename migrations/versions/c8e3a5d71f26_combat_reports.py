# -*- coding: utf-8 -*-

"""Les rapports de combat.

Deux tables neuves, et rien d'autre : la migration reste ADDITIVE. Une base
batie par `create_all` porte une `alembic_version` en retard, et une migration
qui modifierait l'existant (un membre de plus a l'enum SQL des evenements, par
exemple) y casserait. Le rapport a donc sa propre table plutot qu'un type
d'evenement de plus.

Les valeurs d'`attack` des coques et des defenses vivent dans le code, pas en
base : rien a migrer pour elles.

Revision ID: c8e3a5d71f26
Revises: b6c2d914f70a
Create Date: 2026-12-20

"""
import sqlalchemy as sa
from alembic import op


revision = 'c8e3a5d71f26'
down_revision = 'b6c2d914f70a'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'combat_report',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('system_id', sa.Integer(), nullable=False),
        # La date d'arrivee de la flotte, pas celle de la lecture qui l'a
        # constatee.
        sa.Column('fought_at', sa.DateTime(), nullable=False),
        # Les deux camps, en JSON : un rapport est une trace, il ne se
        # recalcule pas quand les valeurs d'attaque changent.
        sa.Column('payload', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['system_id'], ['system.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )

    op.create_table(
        'combat_party',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('report_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('side', sa.String(length=16), nullable=False),
        sa.Column('outcome', sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(['report_id'], ['combat_report.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
        sa.PrimaryKeyConstraint('id'),
    )
    # « Les rapports de ce joueur » est la seule lecture.
    op.create_index('ix_combat_party_user_id', 'combat_party', ['user_id'])


def downgrade():
    op.drop_index('ix_combat_party_user_id', table_name='combat_party')
    op.drop_table('combat_party')
    op.drop_table('combat_report')
