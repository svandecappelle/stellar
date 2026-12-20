# -*- coding: utf-8 -*-

"""
Le combat a l'arrivee d'une flotte, et le rapport qu'en recoivent les camps.

La regle vit dans `app/models/game/combat.py`, pure. Ici, ce qu'elle ne peut
pas faire : reunir les camps depuis la base, appliquer la recherche de chaque
proprietaire, retirer les pertes, ecrire le rapport.

**Le declencheur est paresseux**, comme tout le serveur : il n'y a pas de
boucle de jeu, une arrivee se constate quand on relit les flottes
(`Fleet.catch_up_arrivals`). Le combat est donc joue a la DATE D'ARRIVEE —
depart du voyage plus la somme des sauts — et jamais a la date de lecture. Les
arrivees echues se rattrapent toutes, tous joueurs confondus, dans l'ordre de
leurs dates : sans quoi l'issue dependrait de qui lit le premier.

Deux approximations assumees :

  * la recherche de chaque camp est lue a l'instant de la lecture et non a la
    date d'arrivee — `User.modifiers` encaisse les recherches echues a
    `utcnow`. Une recherche finie entre l'arrivee et la lecture compte donc
    deja ;
  * deux lectures concurrentes pourraient rattraper la meme arrivee. La route
    est videe dans la transaction qui joue le combat, la seconde ne trouve
    donc plus rien a rattraper une fois la premiere validee ; aucun verrou de
    ligne n'est pose.

Les camps : celui qui arrive reunit tout ce que son proprietaire tient dans le
systeme (flottes a l'arret, defenses de ses mondes) ; l'autre, tout ce que les
AUTRES joueurs y tiennent. L'hostilite est celle du blocus — un autre
proprietaire —, et plusieurs etrangers se rangent dans le meme camp : il n'y a
pas encore d'alliance ni de guerre declaree pour les departager. Une flotte en
vol n'appartient a aucun combat : elle n'est qu'au dernier relais franchi.
"""

import json
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from app.application import db
from app.models.base import Base
from app.models.game.combat import CombatRule
from logger import logger


ATTACKER = 'attacker'
DEFENDER = 'defender'


class CombatReport(Base):
    __tablename__ = 'combat_report'

    id = Column(Integer, primary_key=True)
    system_id = Column(Integer, ForeignKey("system.id"), nullable=False)
    #: La date d'arrivee de la flotte, celle ou le combat s'est joue — pas
    #: celle ou quelqu'un l'a constate.
    fought_at = Column(DateTime, nullable=False)
    #: Les deux camps tels que `CombatRule.resolve` les a lus et rendus, en
    #: JSON : un rapport est une trace, il ne se recalcule pas.
    payload = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    parties = relationship("CombatParty", back_populates="report",
                           cascade="all, delete-orphan")

    def __init__(self, system_id, fought_at, payload):
        self.system_id = system_id
        self.fought_at = fought_at
        self.payload = json.dumps(payload, sort_keys=True)

    @classmethod
    def of_user(cls, user, limit=50):
        """Les rapports ou ce joueur a tenu un camp, le plus recent d'abord."""
        return db.session.query(CombatParty)\
            .join(CombatReport, CombatParty.report_id == CombatReport.id)\
            .filter(CombatParty.user_id == user.id)\
            .order_by(CombatReport.fought_at.desc(), CombatReport.id.desc())\
            .limit(limit).all()

    # -- le combat --------------------------------------------------------------

    @classmethod
    def engage(cls, arriving, at):
        """
        Joue le combat que l'arrivee de cette flotte declenche, s'il y en a un.
        ---
        Rend le rapport, ou None quand le systeme n'abrite aucune presence
        etrangere, ou que personne n'y est arme. La flotte qui arrive peut en
        sortir detruite : elle est alors supprimee de la session.

        :param arriving: la flotte, deja posee dans le systeme d'arrivee
        :param at: la date d'arrivee
        """
        from app.models.game.fleet import Fleet
        from app.models.game.territory import Territory

        system_id = arriving.system_id
        user_id = arriving.user_id

        fleets = db.session.query(Fleet)\
            .filter(Fleet.system_id == system_id)\
            .filter(Fleet.travel_route.is_(None))\
            .order_by(Fleet.id).all()
        worlds = db.session.query(Territory)\
            .filter(Territory.system_id == system_id)\
            .filter(Territory.user_id.isnot(None))\
            .order_by(Territory.id).all()

        foreign_fleet = any(f.user_id != user_id and not f.is_empty for f in fleets)
        foreign_world = any(t.user_id != user_id for t in worlds)
        if not foreign_fleet and not foreign_world:
            return None

        # Une batterie commandee avant l'arrivee et livree depuis doit etre
        # la : les chantiers se rattrapent avant qu'on compte les defenses.
        for world in worlds:
            world.update_view()

        sides = {ATTACKER: ([], []), DEFENDER: ([], [])}
        for fleet in fleets:
            side = ATTACKER if fleet.user_id == user_id else DEFENDER
            for ship in sorted(fleet.ships, key=lambda s: s.type.name):
                if ship.count > 0:
                    cls._enlist(sides[side], 'ship', ship, fleet.user)
        for world in worlds:
            side = ATTACKER if world.user_id == user_id else DEFENDER
            for defense in sorted(world.defenses, key=lambda d: d.type.name):
                if defense.count > 0:
                    cls._enlist(sides[side], 'defense', defense, world.user)

        attackers, attacker_rows = sides[ATTACKER]
        defenders, defender_rows = sides[DEFENDER]
        if not defenders:
            return None

        result = CombatRule.resolve(attackers, defenders)
        if not result['fought']:
            return None

        struck = set()
        for rows, side in ((attacker_rows, result['a']), (defender_rows, result['b'])):
            for row, dead in zip(rows, side['lost']):
                if dead:
                    row.decrement(dead)
                    if getattr(row, 'fleet_id', None) is not None:
                        struck.add(row.fleet_id)

        # Une flotte videe PAR CE COMBAT disparait, ses lignes avec elle. Une
        # flotte deja vide avant (creee pour recevoir un chantier, ou dont on a
        # tout transfere) n'a pas ete touchee : elle reste au joueur.
        for fleet in fleets:
            if fleet.id in struck and fleet.is_empty:
                db.session.delete(fleet)

        report = cls(system_id=system_id, fought_at=at, payload={
            ATTACKER: cls._summary(result['a']),
            DEFENDER: cls._summary(result['b']),
        })
        db.session.add(report)
        for side, key in ((result['a'], ATTACKER), (result['b'], DEFENDER)):
            for owner in sorted({line['owner'] for line in side['lines']}):
                report.parties.append(CombatParty(
                    user_id=owner, side=key, outcome=side['outcome']))
        db.session.flush()

        logger.info(f"Combat in system {system_id}", infos=dict(
            system_id=system_id,
            fleet_id=arriving.id,
            fought_at=at.isoformat(),
            attacker=result['a']['outcome'],
            attacker_losses=CombatRule.losses_by_type(result['a']),
            defender_losses=CombatRule.losses_by_type(result['b']),
        ))
        return report

    @staticmethod
    def _enlist(side, kind, row, owner):
        """
        Une ligne de combat, la recherche de son proprietaire appliquee.
        ---
        Ciblee par le NOM du type : un modificateur sans cible porte sur toute
        la portee, un modificateur cible « missile » ou « enemy » n'apparie
        aucun nom de type et reste sans effet ici.
        """
        from app.models.game.modifiers import NO_MODIFIERS, ModifierScope, ModifierType

        lines, rows = side
        modifiers = owner.modifiers if owner is not None else NO_MODIFIERS
        scope = ModifierScope.Ships if kind == 'ship' else ModifierScope.Defenses
        unit = row.type
        lines.append({
            'kind': kind,
            'type': unit.name,
            'owner': owner.id if owner is not None else None,
            'count': row.count,
            'attack': modifiers.apply(unit.value['attack'], scope,
                                      modifier_type=ModifierType.Power, target=unit.name),
            'integrity': modifiers.apply(unit.value['integrity'], scope,
                                         modifier_type=ModifierType.Resistance, target=unit.name),
        })
        rows.append(row)

    @staticmethod
    def _summary(side):
        return {
            'players': sorted({line['owner'] for line in side['lines']}),
            'lines': side['lines'],
            'power': side['power'],
            'losses': CombatRule.losses_by_type(side),
            'outcome': side['outcome'],
        }

    @property
    def content(self):
        return json.loads(self.payload)


class CombatParty(Base):
    """Un joueur dans un combat : son camp, et l'issue lue de son cote."""
    __tablename__ = 'combat_party'

    id = Column(Integer, primary_key=True)
    report_id = Column(Integer, ForeignKey("combat_report.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    side =Column(String(16), nullable=False)
    outcome = Column(String(16), nullable=False)

    report = relationship("CombatReport", back_populates="parties")

    def __init__(self, user_id, side, outcome):
        self.user_id = user_id
        self.side = side
        self.outcome = outcome

    @property
    def serialize(self):
        content = self.report.content
        return {
            'id': self.report.id,
            'system_id': self.report.system_id,
            'fought_at': self.report.fought_at.isoformat(),
            'side': self.side,
            'outcome': self.outcome,
            ATTACKER: content[ATTACKER],
            DEFENDER: content[DEFENDER],
        }
