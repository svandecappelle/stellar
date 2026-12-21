# -*- coding: utf-8 -*-

"""
Le combat a l'arrivee d'une flotte (COMBAT-1).

Trois fils conducteurs :

  · **La regle est pure et fermee.** Meme entree, meme sortie ; des coques
    entieres, la plus petite d'abord. C'est ce que le moteur solo devra
    retrouver a l'egalite pres.
  · **Le combat se joue a la date d'arrivee**, pas a celle de la lecture, et
    son issue ne depend pas de qui lit le premier.
  · **Une flotte civile ne survit pas a une presence armee.**
"""

import json
from datetime import datetime, timedelta

import pytest

from app.models.game import combat as combat_module
from app.models.game.combat import CombatRule, DEFEAT, STALEMATE, VICTORY
from app.models.game.combat_report import CombatParty, CombatReport
from app.models.game.defense import DefenseType
from app.models.game.fleet import Fleet
from app.models.game.modifiers import ModifierScope, ModifierSet, ModifierType
from app.models.game.ship import ShipType
from app.models.game.system import System
from app.models.game.technologies.technology_type import TechnologyType
from app.models.user import User


CIVILIAN_SHIPS = {'ColonyShip', 'Freighter', 'ExtractionPlatform'}


# ── Outillage ────────────────────────────────────────────────────────────────

def rival(session, base_universe, name, position):
    """Un second joueur, installe sur le premier monde d'un systeme neuf."""
    system = System.create(galaxy=base_universe['galaxy'], position=position)
    session.commit()
    user = User.new(username=name, password=name, email='%s@testing.com' % name,
                    territory=system.territories[0])
    session.commit()
    return user, system


def squadron(session, system_id, user, name='escadre', **ships):
    """Une flotte a l'arret, chargee des coques donnees par nom de type."""
    fleet = Fleet.create(system_id=system_id, user=user, name=name)
    for type_name, count in ships.items():
        fleet.add_ships(ship_type=ShipType[type_name], amount=count)
    session.commit()
    return fleet


def arrive(session, fleet, destination_id, seconds_ago=10.0, leg=60.0):
    """
    Met la flotte en route vers `destination_id`, arrivee il y a `seconds_ago`.

    Le voyage est pose a la main plutot que par les liaisons : ce qu'on eprouve
    ici, c'est l'arrivee, pas le chemin.
    """
    fleet.travel_route = json.dumps([fleet.system_id, destination_id])
    fleet.travel_legs = json.dumps([leg])
    fleet.travel_started_at = datetime.utcnow() - timedelta(seconds=leg + seconds_ago)
    session.commit()
    return fleet.arriving_at


def line(type_name, count, kind='ship', owner=1):
    unit = ShipType[type_name] if kind == 'ship' else DefenseType[type_name]
    return {'kind': kind, 'type': type_name, 'count': count, 'owner': owner,
            'attack': unit.value['attack'], 'integrity': unit.value['integrity']}


# ── Les donnees ──────────────────────────────────────────────────────────────

class TestAttackValues:

    def test_no_member_became_an_alias(self):
        # Deux membres aux dictionnaires identiques deviendraient des alias de
        # l'enum : le nom les distingue, ce compte le garantit.
        assert len(ShipType) == 10
        assert len(DefenseType) == 6

    def test_civilians_and_shield_do_not_fire(self):
        for ship in ShipType:
            if ship.name in CIVILIAN_SHIPS:
                assert ship.value['attack'] == 0, ship.name
            else:
                assert ship.value['attack'] > 0, ship.name
        for defense in DefenseType:
            if defense is DefenseType.Shield:
                assert defense.value['attack'] == 0
            else:
                assert defense.value['attack'] > 0, defense.name

    def test_tactical_ai_raises_ship_power(self):
        # La voie « IA tactique » porte Power sur les coques : elle s'applique
        # au nom de type, comme le combat le demande.
        held = ModifierSet(TechnologyType.intelligence_artificielle.modifiers_at(
            level=1, choice='tactique'))
        powered = held.apply(500, ModifierScope.Ships,
                             modifier_type=ModifierType.Power, target='Fighter')
        assert powered == pytest.approx(550)


# ── La regle pure ────────────────────────────────────────────────────────────

class TestCombatRule:

    def test_imports_neither_database_nor_chance(self):
        source = open(combat_module.__file__, encoding='utf-8').read()
        for forbidden in ('import random', 'from random', 'app.application',
                          'import db', 'datetime', 'sqlalchemy'):
            assert forbidden not in source, forbidden

    def test_same_input_same_result(self):
        a = [line('Fighter', 7), line('Cruiser', 1)]
        b = [line('FlackCannon', 3, kind='defense', owner=2), line('Interceptor', 2, owner=2)]
        assert CombatRule.resolve(a, b) == CombatRule.resolve(a, b)

    def test_whole_hulls_smallest_first(self):
        # 3 500 de degats : un chasseur (2 000) tombe, le reste ne couvre pas
        # un second — aucune demi-coque, et le croiseur n'est pas entame.
        lost = CombatRule.losses(CombatRule.normalize(
            [line('Cruiser', 1), line('Fighter', 2)]), 3500)
        assert lost == [0, 1]

    def test_outcomes(self):
        win = CombatRule.resolve([line('Fighter', 10)], [line('Fighter', 2, owner=2)])
        assert (win['a']['outcome'], win['b']['outcome']) == (VICTORY, DEFEAT)
        assert win['b']['lost'] == [2] and win['a']['lost'] == [0]

        even = CombatRule.resolve([line('Fighter', 3)], [line('Fighter', 3, owner=2)])
        assert even['a']['outcome'] == even['b']['outcome'] == STALEMATE

    def test_unarmed_side_is_wiped_out(self):
        result = CombatRule.resolve([line('ColonyShip', 50)], [line('Fighter', 1, owner=2)])
        assert result['a']['lost'] == [50]
        assert result['a']['outcome'] == DEFEAT

    def test_no_weapon_no_fight(self):
        assert not CombatRule.resolve([line('Freighter', 2)], [line('ColonyShip', 1, owner=2)])['fought']


class TestShield:
    """Le bouclier boit les degats avant les batteries (ticket 75)."""

    def test_only_the_shield_absorbs(self):
        # Le critere est structurel (defense a attaque nulle) : ce compte dit
        # qu'il ne designe aujourd'hui que le Shield, et aucune coque.
        absorbing = [d.name for d in DefenseType
                     if CombatRule.absorbs(CombatRule.normalize([line(d.name, 1, kind='defense')])[0])]
        assert absorbing == ['Shield']
        for ship in ShipType:
            assert not CombatRule.absorbs(CombatRule.normalize([line(ship.name, 1)])[0]), ship.name

    def test_shield_spares_the_batteries(self):
        # La meme attaque, le meme monde, avec et sans bouclier : six chasseurs
        # (3 000) abattent une batterie (2 000) a nu, aucune derriere le Shield.
        attack = [line('Fighter', 6)]
        bare = CombatRule.resolve(attack, [line('FlackCannon', 3, kind='defense', owner=2)])
        shielded = CombatRule.resolve(attack, [line('FlackCannon', 3, kind='defense', owner=2),
                                               line('Shield', 1, kind='defense', owner=2)])
        assert bare['b']['lost'] == [1]
        assert shielded['b']['lost'] == [0, 0]
        assert shielded['b']['lost'][0] < bare['b']['lost'][0]

    def test_damage_under_the_reserve_kills_nothing(self):
        lines = CombatRule.normalize([line('FlackCannon', 20, kind='defense'),
                                      line('Shield', 1, kind='defense'), line('Fighter', 4)])
        assert CombatRule.losses(lines, 199999) == [0, 0, 0]

    def test_damage_equal_to_the_reserve_breaks_the_shield_alone(self):
        # La borne suit COMBAT-1 : des degats qui couvrent l'integrite entiere
        # d'une coque l'abattent. Le bouclier tombe, mais il a tout bu : rien
        # ne passe aux batteries.
        lines = CombatRule.normalize([line('FlackCannon', 20, kind='defense'),
                                      line('Shield', 1, kind='defense'), line('Fighter', 4)])
        assert CombatRule.losses(lines, 200000) == [0, 1, 0]

    def test_breached_shield_passes_the_rest_on(self):
        # 230 000 : le bouclier (200 000) tombe, les 30 000 restants abattent
        # quinze batteries — les plus fragiles d'abord, le croiseur intact.
        lines = CombatRule.normalize([line('Cruiser', 2), line('Shield', 1, kind='defense'),
                                      line('FlackCannon', 20, kind='defense')])
        assert CombatRule.losses(lines, 230000) == [0, 1, 15]

    def test_drunk_shields_fall_smallest_first(self):
        # Deux boucliers, 250 000 : un seul est couvert en entier, l'autre a bu
        # le reste sans tomber — rien n'atteint la batterie.
        lines = CombatRule.normalize([line('Shield', 2, kind='defense'),
                                      line('FlackCannon', 1, kind='defense')])
        assert CombatRule.losses(lines, 250000) == [1, 0]

    def test_lone_shield_still_falls(self):
        # Un camp sans arme perd tout, et cette regle passe avant le bouclier.
        result = CombatRule.resolve([line('Fighter', 1)], [line('Shield', 1, kind='defense', owner=2)])
        assert result['b']['lost'] == [1]
        assert result['b']['outcome'] == DEFEAT


# ── A l'arrivee ──────────────────────────────────────────────────────────────

class TestArrival:

    def test_armed_arrival_destroys_the_defender(self, session, base_universe):
        attacker, home = rival(session, base_universe, 'raider', '7_7_7')
        defender, target = rival(session, base_universe, 'holder', '8_8_8')
        held = squadron(session, target.id, defender, Fighter=2)
        held_id = held.id
        fleet = squadron(session, home.id, attacker, Fighter=10)
        arrived = arrive(session, fleet, target.id)

        Fleet.catch_up_arrivals()
        session.commit()

        assert Fleet.get(id=held_id) is None
        assert fleet.system_id == target.id and fleet.size == 10
        report = session.query(CombatReport).one()
        assert report.fought_at == arrived
        outcomes = {p.user_id: p.outcome for p in session.query(CombatParty)}
        assert outcomes == {attacker.id: VICTORY, defender.id: DEFEAT}
        assert report.content['defender']['losses'] == {'Fighter': 2}

    def test_civilian_arrival_is_destroyed(self, session, base_universe):
        settler, home = rival(session, base_universe, 'settler', '7_7_6')
        guard, target = rival(session, base_universe, 'guard', '8_8_6')
        squadron(session, target.id, guard, Fighter=1)
        fleet = squadron(session, home.id, settler, ColonyShip=30)
        fleet_id = fleet.id
        arrive(session, fleet, target.id)

        Fleet.catch_up_arrivals()
        session.commit()

        assert Fleet.get(id=fleet_id) is None
        party = session.query(CombatParty).filter(CombatParty.user_id == settler.id).one()
        assert party.outcome == DEFEAT

    def test_defenses_alone_fight(self, session, base_universe):
        attacker, home = rival(session, base_universe, 'raider', '7_7_5')
        defender, target = rival(session, base_universe, 'walls', '8_8_5')
        world = target.territories[0]
        world.add(type=DefenseType.FlackCannon, amount=2)
        session.commit()
        fleet = squadron(session, home.id, attacker, Fighter=8)
        arrive(session, fleet, target.id)

        Fleet.catch_up_arrivals()
        session.commit()

        assert sum(d.count for d in world.defenses) == 0
        assert session.query(CombatReport).one().content['defender']['losses'] == {'FlackCannon': 2}

    def test_peaceful_arrival_fights_nothing(self, session, base_universe):
        traveller, home = rival(session, base_universe, 'trader', '7_7_4')
        empty = System.create(galaxy=base_universe['galaxy'], position='8_8_4')
        session.commit()
        fleet = squadron(session, home.id, traveller, Fighter=3)
        arrive(session, fleet, empty.id)

        Fleet.catch_up_arrivals()
        session.commit()

        assert session.query(CombatReport).count() == 0
        assert fleet.size == 3

    def test_arrivals_resolve_in_date_order_whoever_reads(self, session, base_universe):
        # Le premier arrive se bat le premier, meme quand c'est le second qui
        # lit : rattrape a la lecture de son seul proprietaire, l'ordre se
        # serait inverse.
        defender, target = rival(session, base_universe, 'holder', '8_8_3')
        first, home_a = rival(session, base_universe, 'first', '7_7_3')
        second, home_b = rival(session, base_universe, 'second', '6_6_3')
        squadron(session, target.id, defender, Fighter=2)
        early = squadron(session, home_a.id, first, Fighter=10)
        late = squadron(session, home_b.id, second, Fighter=1)
        arrive(session, early, target.id, seconds_ago=100.0)
        arrive(session, late, target.id, seconds_ago=50.0)
        late_id = late.id

        Fleet.catch_up(user=second)
        session.commit()

        reports = session.query(CombatReport).order_by(CombatReport.fought_at).all()
        assert len(reports) == 2
        # Le premier combat a balaye le defenseur ; le second oppose les deux
        # arrivants, et le chasseur isole y perit.
        assert reports[0].content['defender']['players'] == [defender.id]
        assert reports[1].content['defender']['players'] == [first.id]
        assert Fleet.get(id=late_id) is None


class TestReportsApi:

    def test_both_sides_read_the_report(self, client, session, base_universe, authentify):
        me = base_universe['users'][0]['model']
        home_world = me.territories[0]
        squadron(session, home_world.system_id, me, Fighter=3)
        raider, home = rival(session, base_universe, 'raider', '7_7_2')
        fleet = squadron(session, home.id, raider, Fighter=3)
        arrive(session, fleet, home_world.system_id)

        authentify(base_universe['users'][0]['dict'])
        answer = client.get('/api/combat/reports')
        assert answer.status_code == 200, answer.json
        [report] = answer.json['reports']
        assert report['side'] == 'defender'
        assert report['outcome'] == STALEMATE
        assert report['attacker']['players'] == [raider.id]

        authentify({'username': 'raider', 'password': 'raider'})
        [report] = client.get('/api/combat/reports').json['reports']
        assert report['side'] == 'attacker'
