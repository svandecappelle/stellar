# -*- coding: utf-8 -*-

"""
Les rapports de combat.

    GET /api/combat/reports    les combats ou le joueur a tenu un camp

Un combat se joue a l'arrivee d'une flotte (voir
`app/models/game/combat_report.py`) ; ce qu'on lit ici en est la trace, la
meme pour les deux camps, avec l'issue lue du cote de celui qui demande.
"""

from flask_login import current_user

from app.application import app, db, json_description, login_required, serialize
from app.models.game.combat_report import CombatReport
from app.models.game.fleet import Fleet


@app.route('/api/combat/reports', methods=['GET'])
@login_required
@serialize
@json_description(file='descriptions/combat.json')
def get_combat_reports():
    """
    Les rapports du joueur, le plus recent d'abord.
    ---
    Les arrivees echues se rattrapent avant : un combat joue sur ses mondes
    par une flotte etrangere doit figurer ici sans attendre que l'autre
    joueur relise ses flottes.
    """
    Fleet.catch_up_arrivals()
    db.session.commit()
    return {
        'reports': CombatReport.of_user(user=current_user.get()),
    }
