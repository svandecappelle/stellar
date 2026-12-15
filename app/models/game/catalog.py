# -*- coding: utf-8 -*-

"""
Le catalogue du jeu tel que le client l'embarque pour jouer sans serveur.

    python -m app.models.game.catalog .../Stellar-Unity/Tests/CatalogFixtures/catalog.json

Le generateur d'echantillons l'ecrit la a chaque passage ; le client l'embarque
sous `Assets/Resources` au moment du build, jamais avant.

Le client solo ne parle a personne : il lui faut les couts, les durees et les
prerequis de l'arbre et des batiments. Les recopier a la main dans le client,
c'est ouvrir une seconde source qui dérive au premier equilibrage. Ce module
est donc la SEULE facon de produire ce fichier, et il n'a pas de serialiseur a
lui :

  · l'arbre passe par `tree()`, la fonction meme que sert
    `/api/technologies/tree` — un test exige l'egalite avec la route ;
  · les batiments sont des lambdas, que JSON ne porte pas : on les tabule par
    niveau, depuis les memes fonctions que lit `Building`.

La sortie est deterministe — cles triees, aucune date — pour qu'un controle
puisse la comparer octet pour octet a ce que le client embarque.
"""

import io
import json
import sys

from app.models.game.buildings import BuildingType
from app.models.game.defense import DefenseType
from app.models.game.fleet import TRAVEL_SECONDS_PER_UNIT
from app.models.game.planet import PlanetArchetype
from app.models.game.settings import PARAMETERS
from app.models.game.ship import ShipType
from app.models.game.technologies.technology_type import (
    technology_requirements, tree)
from app.models.game.territory import ORBITAL_MODULES, ResourceType, Territory


#: Niveaux tabules par batiment, zero compris. Au-dela, la duree (`5 x 3^n`)
#: depasse deja des siecles : aucune partie n'y arrive.
BUILDING_LEVELS = 25


def starting():
    """
    Le stock d'un monde ou l'on s'installe : les defauts des colonnes de
    `Territory`, que le serveur pose a la creation et que `assign` met a
    l'echelle de la galaxie (1 par defaut, la seule echelle du solo).
    ---
    Un monde pose par une visite solo n'a pas de ligne en base, donc pas de
    defaut : sans ce bloc il s'ouvrait a zero partout, et aucun premier
    batiment n'etait payable. Lu sur les colonnes, et non recopie : un
    equilibrage du depart s'applique au solo par le meme chiffre.

    Un objet a cles fixes, et non une liste : ce sont les champs memes de
    `TerritoryResources`, que le client lit tel quel.
    """
    columns = Territory.__table__.columns
    return {resource.name: columns[resource.name].default.arg for resource in ResourceType.stocks()}


def _table(function):
    """Une fonction de niveau, tabulee de 0 a BUILDING_LEVELS - 1."""
    return [function(level) for level in range(BUILDING_LEVELS)]


def buildings():
    """
    Les batiments, un par membre de `BuildingType`, dans l'ordre de l'enum.
    ---
    Les ressources sont rendues en LISTES de `{resource, values}` et non en
    objets indexes : `JsonUtility`, le seul lecteur du client, ne sait pas lire
    un objet dont les cles ne sont pas connues a la compilation.
    """
    described = []
    for building in BuildingType:
        spec = building.value
        entry = {
            'name': building.name,
            'levels': BUILDING_LEVELS,
            'cost': [
                {'resource': resource, 'values': _table(function)}
                for resource, function in sorted(spec.get('cost', {}).items())
            ],
            'gain': [
                {'resource': resource, 'values': _table(function)}
                for resource, function in sorted(spec.get('gain', {}).items())
            ],
            'time': _table(spec['time']),
            # Vide hors extracteur : ce qu'il rend depend du monde, et c'est le
            # client qui croise ce taux avec les materiaux de la planete.
            'extraction': _table(spec['extraction']) if 'extraction' in spec else [],
            # La forme que lit deja la fiche de developpement.
            'technologies': technology_requirements(building),
            # Ce qu'une plateforme orbitale accepte : la seule regle de place
            # que le client ne peut pas deduire du monde (`place_refusal`).
            'orbital': building in ORBITAL_MODULES,
        }
        described.append(entry)
    return described


def catalog():
    """Tout ce que le client solo lit du serveur sans jamais le lui demander."""
    return {
        # Passe une fois par JSON, comme la reponse de la route : le bareme
        # `tiers` est indexe par des ENTIERS, que JSON ecrit en chaines. Triees
        # comme entiers, « 10 » suivait « 9 » ; triees comme chaines, il suit
        # « 1 ». Sans cet aller-retour, l'export et l'echantillon `api-tree.json`
        # ne seraient plus le meme texte, et le client ne pourrait les comparer.
        'technologies': json.loads(json.dumps(tree())),
        'buildings': buildings(),
        # Ce qu'un monde rend selon son archetype, par la fonction meme de
        # `/api/catalog` : un monde solo n'a pas de fiche serveur pour porter
        # ses rendements, et un batiment monte la ne produirait rien.
        'archetypes': json.loads(json.dumps(PlanetArchetype.serialize_all())),
        'starting': starting(),
        'ships': ships(),
        'defenses': defenses(),
        'fleet': fleet(),
        # Les reglages de galaxie, decrits par la serialisation meme que rend
        # `/api/galaxy/<nom>/settings` (champ `parameters`) : le solo les regle
        # sans serveur, et l'ecran de creation les presente avant que la
        # galaxie existe. Un controle du client exige l'egalite au caractere.
        'settings': [parameter.serialize for parameter in PARAMETERS],
    }


def ships():
    """
    Les coques, une par membre de `ShipType`, dans l'ordre de l'enum.
    ---
    Couts et integrite de l'enum, prerequis par `technology_requirements` :
    `JsonUtility` ne lit pas `{"technologies": {"ciblage": 1}}`, et c'est la
    forme indexee que le panneau lit deja pour les batiments. La duree
    d'assemblage n'est pas tabulee — elle depend du chantier naval, et sa
    regle tient dans `fleet()` : la recopier par coque ouvrirait une seconde
    source.
    """
    return [{
        'name': ship.name,
        'base_cost': dict(ship.value['base_cost']),
        'integrity': ship.value['integrity'],
        'technologies': technology_requirements(ship),
    } for ship in ShipType]


def defenses():
    """
    Les batteries, une par membre de `DefenseType`, dans l'ordre de l'enum.
    ---
    La meme forme que `ships()`, pour la meme raison : le client recopiait ces
    couts a la main, avec des prerequis inventes (« Laser tech 5 ») que le
    serveur n'a jamais exiges. La duree suit la regle de `DefenseType.duration`,
    portee par `fleet()`.
    """
    return [{
        'name': defense.name,
        'base_cost': dict(defense.value['base_cost']),
        'integrity': defense.value['integrity'],
        'technologies': technology_requirements(defense),
    } for defense in DefenseType]


def fleet():
    """
    Les constantes du voyage et de l'assemblage.
    ---
    Les reglages de galaxie n'y figurent plus : ils vivent dans `settings`,
    avec leurs bornes, et une partie solo les regle comme une galaxie en
    ligne. Les garder ici a leur defaut ferait une seconde source.
    `ship_seconds_per_integrity` porte la regle de `ShipType.duration`
    (integrite / 2500 x (1 + chantier naval) x 60), et
    `defense_seconds_per_integrity` celle de `DefenseType.duration` — la meme
    aujourd'hui, mais deux regles du serveur qui peuvent diverger.
    """
    return {
        'travel_seconds_per_unit': TRAVEL_SECONDS_PER_UNIT,
        'ship_seconds_per_integrity': 60.0 / 2500,
        'defense_seconds_per_integrity': 60.0 / 2500,
    }


def dumps():
    """Le texte du fichier embarque, octet pour octet."""
    return json.dumps(catalog(), indent=2, sort_keys=True, ensure_ascii=False) + '\n'


def export(path):
    """Ecrit le catalogue ; `newline` fige les fins de ligne sous Windows."""
    with io.open(path, 'w', encoding='utf-8', newline='\n') as out:
        out.write(dumps())
    return path


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit("usage : python -m app.models.game.catalog <chemin du catalog.json>")
    print('wrote %s' % export(sys.argv[1]))
