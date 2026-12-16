# -*- coding: utf-8 -*-

"""
Le catalogue embarque par le client solo (`app/models/game/catalog.py`).

Deux promesses, et chacune a son test : l'export dit la meme chose que la route,
et le fichier que le client embarque est l'export COURANT. La seconde ne se
verifie que si l'on dit ou est le client :

    STELLAR_CLIENT_CATALOG=.../Stellar-Unity/Tests/CatalogFixtures/catalog.json \
        python -m pytest tests/api/game/catalog.py

Le client a sa propre moitie du controle (`SoloCatalogWiringCheck`), qui compare
le fichier embarque a l'echantillon `api-tree.json` regenere depuis la route.
"""

import io
import json
import os

import pytest

from app.models.game import catalog
from app.models.game.buildings import BuildingType
from app.models.game.technologies.technology_type import technology_requirements
from app.models.game.territory import ResourceType


EMBEDDED = os.environ.get('STELLAR_CLIENT_CATALOG')


@pytest.mark.usefixtures("base_universe")
@pytest.mark.usefixtures("authenticate_as_user")
def test_the_export_is_the_published_tree(client):
    """
    Un export qui recopierait la serialisation deriverait de la route sans que
    rien ne casse : le client solo jouerait un autre arbre que le client en
    ligne. On compare donc au JSON que la route sert, pas a `tree()`.
    """
    response = client.get('/api/technologies/tree')
    assert response.status_code == 200

    exported = json.loads(catalog.dumps())['technologies']
    assert exported == response.json


def test_the_export_is_deterministic():
    """Sans quoi aucune comparaison octet pour octet ne tiendrait."""
    assert catalog.dumps() == catalog.dumps()


def test_every_building_is_tabulated_from_its_own_functions():
    exported = {b['name']: b for b in json.loads(catalog.dumps())['buildings']}
    assert set(exported) == {b.name for b in BuildingType}

    for building in BuildingType:
        entry = exported[building.name]
        assert len(entry['time']) == catalog.BUILDING_LEVELS
        assert entry['time'][3] == building.duration(3)
        for cost in entry['cost']:
            assert cost['values'][2] == pytest.approx(building.value['cost'][cost['resource']](2))


#: Ce qu'une colonie doit pouvoir bâtir avant d'avoir rien cherché :
#: `buildings.py` le promet en commentaire, ce test le tient.
FIRST_BUILDINGS = ('power_station', 'mater_extractor', 'farm', 'economical_center', 'depot')


def test_a_settled_world_can_afford_its_first_buildings():
    """
    Le joueur solo s'ouvrait sur un monde a zero, et rien n'etait payable :
    le depart exporte doit couvrir chaque stock, et suffire au premier niveau
    des batiments libres. L'energie est exigee sans etre stockee : c'est la
    centrale au niveau 0 qui la fournit, avant toute construction.
    """
    exported = json.loads(catalog.dumps())
    starting = exported['starting']
    assert set(starting) == {r.name for r in ResourceType.stocks()}

    base_energy = BuildingType.power_station.value['gain']['energy'](0)
    for name in FIRST_BUILDINGS:
        building = BuildingType[name]
        assert not technology_requirements(building), name
        for resource, function in building.value['cost'].items():
            held = base_energy if resource == 'energy' else starting[resource]
            assert held >= function(1), "%s niveau 1 : %s %s > %s" % (name, resource, function(1), held)


@pytest.mark.skipif(not EMBEDDED, reason="STELLAR_CLIENT_CATALOG absent : pas de client a comparer")
def test_the_embedded_catalog_is_the_current_export():
    """
    Le catalogue embarque ne se recopie jamais a la main : s'il differe de
    l'export, il a ete edite ou il est perime, et la partie solo jouerait des
    couts que le serveur n'applique plus.
    """
    with io.open(EMBEDDED, encoding='utf-8', newline='') as embedded:
        assert embedded.read() == catalog.dumps(), (
            "catalogue embarque perime : python -m app.models.game.catalog %s" % EMBEDDED)


def test_every_hull_and_the_travel_rule_are_exported():
    """
    Le solo assemble et fait voyager sans serveur : chaque coque doit porter
    ses couts et son integrite, et la regle de duree doit etre celle de
    `ShipType.duration` — un chantier naval au niveau 0 compte pour un.
    """
    from app.models.game.ship import ShipType

    class Shipyard:
        level = 0

    exported = {ship['name']: ship for ship in catalog.ships()}
    assert set(exported) == {s.name for s in ShipType}
    assert exported['Fighter']['technologies'] == []

    rule = catalog.fleet()
    for ship in ShipType:
        assert exported[ship.name]['base_cost'] == ship.value['base_cost']
        assert abs(ship.value['integrity'] * rule['ship_seconds_per_integrity']
                   - ship.duration(Shipyard())) < 1e-9
    assert rule['travel_seconds_per_unit'] > 0
    # Les reglages ont quitte `fleet` pour `settings` : une copie a leur defaut
    # ici serait une seconde source, que le solo lirait a la place des siens.
    assert 'fleet_speed_multiplier' not in rule
    assert 'build_time_divider' not in rule


def test_every_defense_and_its_rule_are_exported():
    """
    Le solo assemble les batteries sans serveur, et l'onglet des defenses lit
    ses couts ici : chaque piece porte cout, integrite et prerequis de
    `DefenseType`, et la regle de duree est celle de `DefenseType.duration`.
    """
    from app.models.game.defense import DefenseType

    class Shipyard:
        level = 0

    exported = {defense['name']: defense for defense in catalog.defenses()}
    assert set(exported) == {d.name for d in DefenseType}
    assert exported['FlackCannon']['technologies'] == []
    assert [t['name'] for t in exported['LaserArtillery']['technologies']] == ['laser']

    rule = catalog.fleet()
    for defense in DefenseType:
        assert exported[defense.name]['base_cost'] == defense.value['base_cost']
        assert exported[defense.name]['integrity'] == defense.value['integrity']
        assert abs(defense.value['integrity'] * rule['defense_seconds_per_integrity']
                   - defense.duration(Shipyard())) < 1e-9


def test_catalog_settings_are_the_api_parameters():
    """
    La section `settings` est la liste `parameters` de la route, au caractere
    pres : le client compare les deux, et l'ecran de creation lit la premiere
    faute de galaxie a interroger.
    """
    from app.models.game.settings import PARAMETERS

    assert catalog.catalog()['settings'] == [p.serialize for p in PARAMETERS]
