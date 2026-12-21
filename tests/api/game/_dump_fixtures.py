# -*- coding: utf-8 -*-

"""
Ecrit les echantillons que lit le controle batch du client Unity.

Un generateur, pas un test : il ne verifie rien que la suite ne verifie deja.
Il ne s'execute que si on lui dit ou ecrire, sinon un `pytest` ordinaire irait
deposer des fichiers hors du depot.

    FIXTURE_OUT=.../Stellar-Unity/Tests \
        python -m pytest tests/api/game/_dump_fixtures.py -s

`FIXTURE_OUT` designe le dossier `Tests` du projet Unity ; chaque famille
d'echantillons va dans son sous-dossier, celui que son controle lit.

Les echantillons servent aux controles en mode batch du client : `JsonUtility`
apparie par nom de champ et en silence, une cle renommee ici laisse le client
a zero sans rien dire. Un echantillon perime est donc pire qu'absent — il fait
passer un controle sur un contrat qui n'existe plus.
"""

from datetime import datetime, timedelta
import io
import json
import os

import pytest

from app.models.game.buildings import BuildingType
from app.models.game.planet import PlanetArchetype
from app.models.game.ship import ShipType
from app.models.game.territory import Territory

from tests.api.game.colonisation import grant, me, orbit, world


OUT = os.environ.get('FIXTURE_OUT')


def write(name, payload, family='DevelopmentFixtures', situation=None):
    """
    Ecrit une reponse, et a cote d'elle la situation qui l'a produite.

    `situation` part dans `<nom>.situation.json`. Le controle de parite du
    moteur solo la rejoue et compare sa reponse a celle-ci : sans elle, une
    reponse ne dit pas de quoi elle est la reponse, et un controle qui
    devinerait l'entree ne prouverait que sa propre supposition.
    """
    folder = os.path.join(OUT, family)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    path = os.path.join(folder, name)
    with io.open(path, 'w', encoding='utf-8') as out:
        out.write(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))
    print('wrote %s' % path)

    if situation is not None:
        write(name[:-len('.json')] + '.situation.json', situation, family=family)


def situation(user, reference_at, worlds=(), target=None):
    """
    La situation d'entree d'une reponse : le joueur, les mondes, les orbites.

    `reference_at` est capture UNE fois par generateur, avant tout le reste :
    le client rapporte les instants de la reponse a lui, jamais a l'heure du
    controle. Un `utcnow` relu a chaque ecriture decalerait chaque echantillon
    de quelques millisecondes, et deux runs ne rendraient plus la meme chose.

    Les regles n'y sont PAS : ni prerequis resolus, ni motifs. Le client les
    tient de son cote ; s'il les lisait ici, une regle changee sur le serveur
    changerait l'entree en meme temps que la reponse, et le controle resterait
    vert sur une divergence.
    """
    from app.models.game.fleet import Fleet
    from app.models.game.technologies.technology import Technology

    def owner(territory):
        if not territory.user_id:
            return 'none'
        return 'self' if territory.user_id == user.id else 'other'

    def orbiting(territory):
        return [
            {'hull': ship.type.name, 'count': ship.count}
            for fleet in Fleet.in_orbit_of(territory=territory, user=user)
            for ship in fleet.ships if ship.count > 0
        ]

    return {
        'reference_at': reference_at.isoformat(),
        'player': {
            'territories': [
                {'id': t.id, 'galaxy': t.galaxy_name, 'capital': bool(t.is_capital)}
                for t in (user.territories or [])
            ],
            'technologies': dict(Technology.levels(user=user)),
        },
        'worlds': [
            {
                'id': t.id,
                'galaxy': t.galaxy_name,
                'system_id': t.system_id,
                'archetype': t.planet_archetype.name if t.planet_archetype else None,
                'owner': owner(t),
                'orbit': orbiting(t),
            }
            for t in worlds
        ],
        'target': target.id if target is not None else None,
    }


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump(client, session, base_universe):
    reference_at = datetime.utcnow()
    user = me(session, base_universe)

    colony = user.territories[0]
    colony.archetype = PlanetArchetype.telluric
    session.commit()

    answer = client.get('/api/territory/%d' % colony.id)
    assert answer.status_code == 200
    write('territory-colony.json', answer.json,
          situation=situation(user, reference_at, worlds=[colony], target=colony))

    grant(session, user, forage=3)
    target = world(session, base_universe, PlanetArchetype.gas_giant)
    orbit(session, target, user, ShipType.ExtractionPlatform)
    assert client.post('/api/territory/%d' % target.id).status_code in (200, 201)

    platform = Territory.get(id=target.id)
    answer = client.get('/api/territory/%d' % platform.id)
    assert answer.status_code == 200
    write('territory-platform.json', answer.json,
          situation=situation(user, reference_at, worlds=[platform], target=platform))

    # Le monde qui se meurt : coupe du reseau, eteint, et son compte a rebours
    # en cours. C'est le seul cas pour lequel l'alerte existe, et le seul ou la
    # date de secession est remplie.
    dying = world(session, base_universe, PlanetArchetype.telluric, position=4)
    dying.assign(user=user)
    dying.is_capital = False
    dying.stability = 0
    # Derive de l'instant de reference, pas d'un second `utcnow` : l'ecart
    # entre les deux est exactement ce que le client doit retrouver.
    dying.unstable_since = reference_at - timedelta(days=1, hours=6)
    session.commit()

    answer = client.get('/api/territory/%d' % dying.id)
    assert answer.status_code == 200
    assert answer.json['holding']['deactivated'] is True
    write('territory-dying.json', answer.json,
          situation=situation(user, reference_at, worlds=[dying], target=dying))

    # Le monde d'un autre, tel qu'il apparait dans la liste d'un systeme : sans
    # bloc de tenue. C'est l'echantillon qui prouve que l'alerte SE TAIT quand
    # le serveur ne dit rien — `JsonUtility` construit l'objet imbrique meme
    # absent, et le bloc vide s'y lirait sinon comme « monde isole ».
    from app.models.user import User

    rival = User.new(username="rivale", password="motdepasse",
                     email="rivale@testing.com")
    foreign = world(session, base_universe, PlanetArchetype.telluric, position=5)
    foreign.assign(user=rival)
    session.commit()

    answer = client.get('/api/system/%d/territories' % foreign.system_id)
    assert answer.status_code == 200
    shown = next(t for t in answer.json['territories'] if t['id'] == foreign.id)
    assert shown['holding'] is None
    write('territory-foreign.json', shown)

    # Une ligne ouverte, avec ses flux dans les deux sens : ce que lit le
    # panneau de commerce. Posee par le modele plutot que par la route — c'est
    # la FORME de la reponse qu'on echantillonne, pas le geste qui l'ouvre.
    from app.models.game.trade import TradeLine

    line = TradeLine(user_id=user.id, origin_id=colony.id,
                     destination_id=platform.id,
                     flows=[{'resource': 'food', 'rate': 280.0, 'to_origin': False},
                            {'resource': 'hydrogen', 'rate': 120.0, 'to_origin': True}])
    session.add(line)
    colony.get_building(building_type=BuildingType.depot).level = 2
    platform.get_building(building_type=BuildingType.depot).level = 1
    session.commit()

    answer = client.get('/api/trade')
    assert answer.status_code == 200
    assert answer.json['lines'][0]['throughput'] > 0
    write('trade-lines.json', answer.json)

    # Les batteries que tient un monde : ce que lit l'onglet des defenses pour
    # son « xN ». `Defense.serialize` rend `quantity` et non le `count` de la
    # colonne — exactement le genre de nom que JsonUtility laisse a zero.
    from app.models.game.defense import Defense, DefenseType

    battery = next((d for d in colony.defenses if d.type == DefenseType.FlackCannon), None)
    if battery is None:
        battery = Defense(colony.id, DefenseType.FlackCannon)
        session.add(battery)
    battery.increment(2)
    session.commit()

    answer = client.get('/api/territory/%d/defenses' % colony.id)
    assert answer.status_code == 200
    assert any(d['type'] == 'FlackCannon' and d['quantity'] >= 2 for d in answer.json)
    write('territory-defenses.json', answer.json)


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
def test_dump_territory_rules():
    """
    Les constantes du cycle d'un territoire, telles que le serveur les lit.

    Le moteur solo du client les porte (`SoloSettings`) ; son controle les
    compare a ce fichier plutot qu'a des nombres recopies a cote. Un
    equilibrage fait ici sans etre reporte la-bas fait tomber le controle,
    au lieu de laisser les deux modes jouer a deux rythmes.
    """
    from app.models.game import territory as rules

    write('territory-rules.json', {
        'food_per_population_hour': rules.FOOD_PER_POPULATION_HOUR,
        'population_growth_rate': rules.POPULATION_GROWTH_RATE,
        'population_seed': rules.POPULATION_SEED,
        'stability_max': rules.STABILITY_MAX,
        'stability_min': rules.STABILITY_MIN,
        'stability_recovery_hour': rules.STABILITY_RECOVERY_HOUR,
        'stability_decay_hour': rules.STABILITY_DECAY_HOUR,
        'stability_floor_factor': rules.STABILITY_FLOOR_FACTOR,
        'stability_isolation_hour': rules.STABILITY_ISOLATION_HOUR,
        'cracking_ratio': rules.CRACKING_RATIO,
        # Les durees, en secondes : ce que le reglage unique du client doit
        # rendre a son facteur 1.
        'hour_seconds': 3600,
        'secession_seconds': rules.SECESSION_DAYS * 86400,
    })


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_empire(client, session, base_universe):
    """
    Un empire entier en mauvais etat, pour le fil d'alertes du client.

    Le fil n'invente aucune regle : la chaine qui tue un monde — coupe du
    reseau, stabilite qui descend d'un point par heure, extinction a zero,
    secession trois jours plus tard — est appliquee ici depuis toujours, et le
    client recevait deja les champs qui la racontent. Il les jetait.

    Quatre mondes, un par branche de la decision :

      · la capitale, qui va bien — aucune alerte ;
      · un monde relie mais ETRANGLE : une flotte etrangere tient l'orbite, la
        ligne reste ouverte et ne raccorde plus rien ;
      · un monde raccorde et AFFAME — reserve vide, recolte insuffisante ;
      · un monde eteint dont la secession est datee — le seul qui porte une
        echeance.

    Les deux reponses sont prises A LA FIN, apres que tout est en place : elles
    decrivent le meme instant, comme les deux appels que le client enchaine.
    Un echantillon de mondes pris avant les lignes aurait montre un empire qui
    n'a jamais existe.

    Un ordre de gravite recopie a la main dans le client divergerait au premier
    equilibrage. C'est la reponse du serveur qui tranche, et c'est elle qu'on
    echantillonne.
    """
    from app.models.game.fleet import Fleet
    from app.models.game.trade import TradeLine
    from app.models.user import User

    reference_at = datetime.utcnow()
    user = me(session, base_universe)

    capital = user.territories[0]
    capital.is_capital = True
    capital.archetype = PlanetArchetype.telluric
    capital.get_building(building_type=BuildingType.depot).level = 3
    session.commit()

    # Le monde etrangle : relie a la capitale, et pourtant coupe.
    squeezed = world(session, base_universe, PlanetArchetype.telluric, position=4)
    squeezed.assign(user=user)
    squeezed.is_capital = False
    squeezed.stability = 40
    squeezed.get_building(building_type=BuildingType.depot).level = 1
    session.commit()

    # L'affame : raccorde pour de bon, mais avec plus de bouches que la
    # recolte n'en couvre et rien dans la reserve.
    hungry = world(session, base_universe, PlanetArchetype.telluric, position=5)
    hungry.assign(user=user)
    hungry.is_capital = False
    hungry.get_building(building_type=BuildingType.depot).level = 1
    hungry.food = 0
    hungry.population = (hungry.population_capacity * 10) + 1000
    session.commit()

    # L'eteint, et son compte a rebours en cours.
    dying = world(session, base_universe, PlanetArchetype.telluric, position=6)
    dying.assign(user=user)
    dying.is_capital = False
    dying.stability = 0
    dying.unstable_since = reference_at - timedelta(days=1, hours=6)
    session.commit()

    session.add(TradeLine(
        user_id=user.id, origin_id=capital.id, destination_id=squeezed.id,
        flows=[{'resource': 'food', 'rate': 100.0, 'to_origin': False}]))
    session.add(TradeLine(
        user_id=user.id, origin_id=capital.id, destination_id=hungry.id,
        flows=[{'resource': 'food', 'rate': 100.0, 'to_origin': False}]))
    session.commit()

    # La flotte qui etrangle. Le blocus est un robinet, pas une demolition :
    # la ligne reste ouverte, et c'est pour cela qu'aucune fiche de monde ne
    # dit a elle seule ce qui se passe.
    rival = User.new(username="assiegeante", password="motdepasse",
                     email="assiegeante@testing.com")
    session.commit()
    session.add(Fleet(user_id=rival.id, system_id=squeezed.system_id))
    session.commit()

    answer = client.get('/api/territories')
    assert answer.status_code == 200
    worlds = {t['id']: t for t in answer.json['territories']}

    assert worlds[capital.id]['holding']['connected'] is True, \
        "la capitale est raccordee par definition"
    assert worlds[squeezed.id]['holding']['connected'] is False, \
        "une ligne bloquee ne raccorde plus rien"
    assert worlds[squeezed.id]['holding']['deactivated'] is False, \
        "coupe n'est pas eteint : la stabilite descend encore"
    assert worlds[hungry.id]['holding']['connected'] is True, \
        "l'affame est bien au bout d'une ligne coulante"
    assert worlds[hungry.id]['starving'] is True, \
        "reserve vide et recolte insuffisante : le monde a faim"
    assert worlds[dying.id]['holding']['secedes_at'], \
        "le monde eteint doit porter sa date de secession"
    empire = answer.json

    answer = client.get('/api/trade')
    assert answer.status_code == 200
    blocked = [l for l in answer.json['lines'] if l['blockaded']]
    flowing = [l for l in answer.json['lines'] if not l['blockaded']]
    assert blocked, "la flotte etrangere doit bloquer une ligne"
    assert flowing, "l'autre ligne doit rester coulante"
    write('trade-blockade.json', answer.json, family='AlertFixtures')

    # La situation, prise APRES les deux lectures : l'etat qu'elles ont laisse,
    # que le moteur solo rejoue sans temps ecoule. Le blocus y est un FAIT : le
    # moteur n'a pas de flotte rivale, et recopier la regle du blocus pour le
    # retrouver sortirait du perimetre de la parite — c'est le reseau qu'on
    # eprouve, pas les flottes.
    lines = TradeLine.of(user=user, open_only=False)
    write('territories-empire.json', empire, family='AlertFixtures', situation={
        'reference_at': reference_at.isoformat(),
        'worlds': [
            {
                'id': t.id,
                'system_id': t.system_id,
                'capital': bool(t.is_capital),
                'stability': float(t.stability or 0),
                'unstable_since': t.unstable_since.isoformat() if t.unstable_since else None,
                'food': float(t.food or 0),
                'population': float(t.population or 0),
                'depot': int(t.get_building(building_type=BuildingType.depot).level or 0),
            }
            for t in (user.territories or [])
        ],
        'lines': [
            {
                'id': line.id,
                'origin_id': line.origin_id,
                'destination_id': line.destination_id,
                'flows': line.flows,
                'blockaded': bool(line.is_blockaded),
            }
            for line in lines
        ],
    })


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_works(client, session, base_universe):
    """
    La vue d'empire avec ses chantiers, pour le rail des orbites et le panneau
    « Works » du client.

    Trois mondes, trois systemes, un par branche de ce que le client en tire :

      · A et B, chacun un chantier de batiment, de durees nettement
        differentes — le panneau trie par temps restant, et un ordre qui
        tiendrait a quelques secondes ne prouverait rien ;
      · C, aucun chantier et un batiment abordable : le « monde au repos ».

    Les chantiers partent par la VRAIE route d'amelioration, jamais inseres a
    la main : c'est la forme de l'evenement qu'elle rend — `eventType`,
    `extraArgs`, les dates — que le client lit, et une ligne posee par le
    modele pourrait diverger de ce que la route ecrit.
    """
    user = me(session, base_universe)

    # A : le monde de depart. Un extracteur deja au niveau 3, pour que son
    # niveau suivant dure nettement plus que celui de B (5 × 3^3 contre 5 × 3^0
    # secondes, avant reglages). La centrale large couvre l'energie qu'il
    # consomme deja ET celle que le niveau 4 exige.
    first = user.territories[0]
    first.archetype = PlanetArchetype.telluric
    first.add(type=BuildingType.power_station, amount=8)
    first.add(type=BuildingType.mater_extractor, amount=3)
    first.iron, first.carbon, first.silicium = 10 ** 7, 10 ** 7, 10 ** 7
    session.commit()

    # B : un autre systeme, l'extracteur au niveau zero.
    second = world(session, base_universe, PlanetArchetype.telluric, position=4)
    second.assign(user=user)
    second.is_capital = False
    second.add(type=BuildingType.power_station, amount=1)
    session.commit()

    # C : un troisieme systeme, de quoi construire et rien en cours. La
    # centrale fournit l'energie que l'extracteur exige : sans elle, le monde
    # serait « en attente » et non « au repos ».
    idle = world(session, base_universe, PlanetArchetype.telluric, position=5)
    idle.assign(user=user)
    idle.is_capital = False
    idle.add(type=BuildingType.power_station, amount=1)
    session.commit()

    # Des noms poses a la main : `System.create` n'en donne aucun, et le
    # panneau affiche le systeme de chaque chantier. Trois `None` passeraient
    # pour « le meme systeme » et ne prouveraient rien de la colonne.
    for territory, label in ((first, 'Achernar'), (second, 'Betelgeuse'), (idle, 'Capella')):
        territory.system.name = label

    # De quoi payer les commandes d'unites plus bas : le titane, les credits et
    # les bras, qu'un monde neuf n'a pas. Poses AVANT toute requete, comme le
    # reste du stock : une requete peut laisser ces objets hors de la session,
    # et un stock ecrit ensuite ne partait pas en base — la commande etait
    # refusee faute de titane, le generateur s'arretait sans rien ecrire, et
    # l'echantillon gardait l'ancienne forme sans un mot.
    first.titanium, first.credits = 10 ** 7, 10 ** 7
    first.population = max(first.population or 0, 100)
    idle.iron, idle.credits = 10 ** 7, 10 ** 7
    idle.population = max(idle.population or 0, 100)
    session.commit()
    ids = {'first': first.id, 'second': second.id, 'idle': idle.id}

    # Les commandes d'unites, une par sorte, par les VRAIES routes : Works, la
    # fiche et la vue Empire lisent `quantity`, `initialQuantity` et
    # `unitaryDuration` dans `extraArgs`, et le client en tire le restant
    # entre deux lectures. Une cle renommee ici le laisserait fige, sans un mot.
    #
    # A : trois chasseurs, sur le monde qui a aussi un chantier de batiment.
    # C : trois batteries, sur le monde au repos — une commande n'occupe pas le
    # chantier, et le controle exige qu'il reste « au repos ».
    # Aucune des deux ne demande de technologie.
    #
    # AVANT les chantiers de batiment, et ce n'est pas un detail : la relation
    # rend les evenements dans l'ordre de leur creation, et la comparaison de
    # forme des echantillons lit un tableau sur son premier element. Partie
    # apres, la commande de A suivait un evenement `building` et n'etait vue de
    # personne — l'echantillon passait pour inchange, n'etait pas recopie, et le
    # contrat declarait `initialQuantity` et `unitaryDuration` muets.
    for key, kind, unit in (('first', 'ship', 'Fighter'), ('idle', 'defense', 'FlackCannon')):
        answer = client.post('/api/territory/%d/%s' % (ids[key], kind),
                             json={"items": [{"type": unit, "quantity": 3}]})
        assert answer.status_code == 200, (kind, answer.json)

    for key in ('first', 'second'):
        answer = client.post('/api/territory/%d/mater_extractor' % ids[key])
        assert answer.status_code == 200, answer.json

    # Un corps vide, comme le client (`RestClient.Post(url, null)`).
    answer = client.post('/api/galaxy/%s/empire' % base_universe['galaxy'].name)
    assert answer.status_code == 200, answer.json

    worlds = {w['id']: w for w in answer.json['worlds']}
    # Le controle du client compte trois mondes : un monde de plus, venu de
    # l'univers de base, y serait un « au repos » qu'on n'a pas pose.
    assert set(worlds) == {first.id, second.id, idle.id}, sorted(worlds)
    works ={tid: [e for e in worlds[tid]['events'] if e['eventType'] == 'building']
             for tid in (first.id, second.id, idle.id)}
    assert len(works[first.id]) == 1 and len(works[second.id]) == 1
    assert not works[idle.id], "le monde au repos ne doit rien construire"
    assert works[first.id][0]['finishingAt'] != works[second.id][0]['finishingAt'], \
        "deux chantiers de meme duree ne donnent aucun ordre a prouver"
    assert worlds[first.id]['system']['name'] != worlds[second.id]['system']['name']

    # Les commandes rendues par la vue d'empire, avec ce que le decompte lit.
    for tid, kind, unit in ((first.id, 'ship', 'Fighter'), (idle.id, 'defense', 'FlackCannon')):
        orders = [e for e in worlds[tid]['events'] if e['eventType'] == kind]
        assert len(orders) == 1, worlds[tid]['events']
        args = orders[0]['extraArgs']
        assert args['name'] == unit
        assert args['initialQuantity'] == 3 and args['quantity'] == 3, args
        assert args['unitaryDuration'] > 0, args
    assert worlds[first.id]['events'][0]['eventType'] == 'ship', \
        "la commande doit preceder le chantier, sinon la forme ne la voit pas"
    write('galaxy-empire.json', answer.json)


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_claims(client, session, base_universe):
    """
    Les offres de prise d'un systeme, pour `PlanetContextWiringCheck`.

    Le menu contextuel du client de jeu dessine ses entrees a partir de ce bloc
    `claim` : le geste, la coque a amener, ce qui manque et pourquoi. Il ne
    rejoue aucune regle — mais il en LIT une, et une cle renommee ici le
    laisserait proposer « coloniser » sur un monde que le serveur refuse, ou
    l'inverse, sans rien dire.

    Un systeme et quatre mondes, chacun dans un etat different : celui qu'on
    tient, celui qu'un autre tient, un monde libre a coloniser, et un corps sans
    surface a arrimer. C'est la table de decision entiere du menu.

    Le catalogue part avec : c'est lui qui nomme toutes les coques du serveur, et
    le controle s'en sert pour verifier que le chantier du client peut construire
    celles qu'une prise reclame. Trois d'entre elles manquaient — dont le
    vaisseau de colonisation — et rien ne le disait : le joueur ne pouvait tout
    simplement pas coloniser.
    """
    reference_at = datetime.utcnow()
    user = me(session, base_universe)

    # Le systeme qu'on echantillonne : celui du monde de depart, pour que la
    # reponse porte a la fois un monde a nous et des mondes libres.
    home = user.territories[0]
    system = home.system

    # Un monde libre et colonisable, dans le meme systeme.
    free = Territory.create(system_id=system.id, position_in_system=7)
    free.archetype = PlanetArchetype.telluric
    free.deposits = PlanetArchetype.telluric.roll_deposits()

    # Un corps sans surface : celui-la s'arrime, il ne se colonise pas.
    giant = Territory.create(system_id=system.id, position_in_system=8)
    giant.archetype = PlanetArchetype.gas_giant
    giant.deposits = PlanetArchetype.gas_giant.roll_deposits()

    # Et le monde d'un autre, qu'aucune coque ne prendra.
    from app.models.user import User

    rival = User.new(username="voisine", password="motdepasse",
                     email="voisine@testing.com")
    taken = Territory.create(system_id=system.id, position_in_system=9)
    taken.archetype = PlanetArchetype.telluric
    taken.deposits = PlanetArchetype.telluric.roll_deposits()
    session.commit()
    taken.assign(user=rival)
    session.commit()

    answer = client.get('/api/system/%d/territories' % system.id)
    assert answer.status_code == 200

    offers = {t['id']: t['claim'] for t in answer.json['territories']
              if t.get('claim')}
    assert offers[free.id]['hull'] == ShipType.ColonyShip.name, \
        "un monde libre se prend avec un vaisseau de colonisation"
    assert offers[giant.id]['hull'] == ShipType.ExtractionPlatform.name, \
        "un corps sans surface se prend avec une plateforme"
    assert offers[taken.id]['taken'] is True
    worlds = (session.query(Territory).filter_by(system_id=system.id)
              .order_by(Territory.id).all())
    write('system-territories.json', answer.json, family='ClaimFixtures',
          situation=situation(user, reference_at, worlds=worlds))

    catalogue = client.get('/api/catalog')
    assert catalogue.status_code == 200
    assert catalogue.json['ships'], "le catalogue ne nomme aucune coque"
    write('catalog.json', catalogue.json, family='ClaimFixtures')

    # Le meme systeme, vu par quelqu'un qui n'a encore rien : sa premiere prise
    # ne demande ni coque ni technologie, et c'est le seul cas ou `first` vaut
    # vrai. Le client en depend — c'est ainsi qu'un compte neuf s'installe — et
    # c'est le seul chemin de colonisation qui marchait avant que le chantier
    # ne sache construire un vaisseau de colonisation.
    newcomer = User.new(username="nouvelle", password="motdepasse",
                        email="nouvelle@testing.com")
    session.commit()
    assert newcomer.id
    assert client.post('/api/auth/login', json={
        "username": "nouvelle", "password": "motdepasse"}).status_code == 200

    answer = client.get('/api/system/%d/territories' % system.id)
    assert answer.status_code == 200
    offers = [t['claim'] for t in answer.json['territories'] if t.get('claim')]
    assert any(o['first'] and o['available'] for o in offers),         "un compte sans monde doit pouvoir s'installer quelque part"
    assert all(not o['hull'] for o in offers if o['first']),         "une premiere prise ne demande aucune coque"
    write('system-territories-newcomer.json', answer.json, family='ClaimFixtures',
          situation=situation(newcomer, reference_at, worlds=worlds))


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_claim_route(client, session, base_universe):
    """
    La prise par la vraie route, pour le controle de parite du moteur solo.

    Les offres ne suffisent pas : la route a ses propres motifs (« Territory
    already has an owner » en 409, sans point final), distincts de ceux de
    `claim_refusal`, et c'est elle qui decide de la population, de la
    capitale et de l'orbite. Chaque cas part avec la situation prise AVANT la
    requete — c'est elle que le client rejoue.

    Un refus s'ecrit `{status, message}` : le statut fait partie du contrat,
    un 409 et un 400 n'envoient pas le joueur au meme endroit.
    """
    reference_at = datetime.utcnow()
    user = me(session, base_universe)

    def attempt(name, target):
        before = situation(user, reference_at, worlds=[target], target=target)
        answer = client.post('/api/territory/%d' % target.id)
        if answer.status_code in (200, 201):
            payload = answer.json
        else:
            payload = {'status': answer.status_code,
                       'message': answer.json['message']}
        write(name, payload, family='ClaimFixtures', situation=before)
        return answer.status_code

    # Un joueur sans monde : la premiere prise, et son seul refus.
    for territory in list(user.territories):
        territory.user_id = None
        territory.is_capital = False
    session.commit()

    desert = world(session, base_universe, PlanetArchetype.desert, position=2)
    assert attempt('claim-refused-first-not-telluric.json', desert) == 400

    home = world(session, base_universe, PlanetArchetype.telluric, position=3)
    assert attempt('claim-first.json', home) == 200

    # Le meme monde, une seconde fois : le refus de la route, pas celui du modele.
    assert attempt('claim-refused-owned.json', home) == 409

    # Installe : il faut une coque en orbite, puis la technologie.
    bare = world(session, base_universe, PlanetArchetype.telluric, position=4)
    assert attempt('claim-refused-no-hull.json', bare) == 400

    ice = world(session, base_universe, PlanetArchetype.ice, position=5)
    orbit(session, ice, user, ShipType.ColonyShip)
    assert attempt('claim-refused-technology.json', ice) == 400

    colony = world(session, base_universe, PlanetArchetype.oceanic, position=6)
    orbit(session, colony, user, ShipType.ColonyShip)
    assert attempt('claim-colony.json', colony) == 200

    grant(session, user, forage=3)
    giant = world(session, base_universe, PlanetArchetype.gas_giant, position=7)
    orbit(session, giant, user, ShipType.ExtractionPlatform)
    assert attempt('claim-platform.json', giant) == 200


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_galaxy(client, session, base_universe):
    """
    Une galaxie neuve et un systeme visite, pour `SoloGalaxyWiringCheck`.

    Le moteur solo du client imite ces deux reponses sans serveur. Ses etoiles
    ne seront jamais celles-ci — les generateurs aleatoires de Python et de C#
    different — et le controle n'exige donc pas l'egalite : il compare les
    NOMS de champs et les valeurs autorisees.

    Tout passe par les vraies routes, dans l'ordre du client : creation,
    enregistrement des etoiles par lots, puis creation d'un systeme a la
    premiere visite. C'est la forme de ce que ces routes ecrivent qu'on
    echantillonne, pas un modele pose a la main.
    """
    name = 'fixture-solo'

    # Les reglages tels que le client les envoie : GalaxyApi.InitializeGalaxy
    # poste les options de la fabrique ENTIERES, sous la forme que JsonUtility
    # ecrit (un enum est un entier). La route les range sans les lire et les
    # rend telles quelles. Un sous-ensemble ferait passer chaque champ omis
    # pour un champ que le serveur ne rend jamais — le controle de contrat les
    # donnait tous pour muets.
    #
    # Les palettes partent VIDES, comme le constructeur de GalaxyProperties les
    # pose. Une couleur est un UnityEngine.Color : ses champs r/g/b/a ne sont
    # declares par aucune classe du client, et le controle de contrat les
    # donnait pour jetes alors que JsonUtility les lit. Le serveur ne regarde
    # pas dedans ; seul le NOM de chaque palette est a echantillonner.
    properties = {
        'numArms': 3,
        'armSeparationDistance': 2.0943952,
        'armOffsetMax': 1.5,
        'rotationFactor': 5.0,
        'randomOffsetXY': 0.01,
        'galaxySize': 60.0,
        'sizeMultiplicator': 9.0,
        'galaxyHeight': 0.25,
        'smallStarsColors': [],
        'smallStarsColorWeights': [3.0, 1.0],
        'bigStarsColors': [],
        'bigStarsColorWeights': [1.0],
        'centerStarsColors': [],
        'centerStarsColorWeights': [1.0],
        'colors': [],
        'colorIntensity': 1.0,
        'selectableSystems': [],
        'scheme': 0,
        'bicolor': False,
    }
    answer = client.post('/api/galaxy/create', json={
        'name': name, 'sectors': 3, 'properties': properties})
    assert answer.status_code in (200, 201), answer.json

    stars = [{'position': {'x': 10.0 + i, 'y': 0.1 * i, 'z': -5.0 - i},
              'characteristics': {'colorBase': 'FFD27F', 'colorCell': 'A86B2C'}}
             for i in range(3)]
    answer = client.post('/api/galaxy/batch_initialize', json={
        'galaxy_name': name, 'systems': stars})
    assert answer.status_code < 300, answer.json

    answer = client.get('/api/galaxy/%s/systems' % name)
    assert answer.status_code == 200
    assert len(answer.json['systems']) == len(stars)
    write('galaxy-systems.json', answer.json, family='GalaxyFixtures')

    # La premiere visite, comme SystemManager l'envoie : des rangs a partir de
    # zero, une apparence par monde, un archetype pour la seule geante — le
    # serveur tire celui des autres, ou le deduit de l'apparence.
    system_id = answer.json['systems'][0]['id']
    worlds = [
        {'name': 'Planet 1', 'position': 0,
         'characteristics': {'planeteScheme': 'Arkas',
                             'position': {'x': 1600.0, 'y': 0.0, 'z': 0.0}}},
        {'name': 'Planet 2', 'position': 1,
         'characteristics': {'planeteScheme': 'Hoth',
                             'position': {'x': 0.0, 'y': 0.0, 'z': 2000.0}}},
        {'name': 'Gas Giant 3', 'position': 2, 'archetype': 'gas_giant',
         'characteristics': {'planeteScheme': 'gas_giant', 'seed': 1234,
                             'position': {'x': -2400.0, 'y': 0.0, 'z': 0.0}}},
    ]
    answer = client.post('/api/system/%d' % system_id, json={'territories': worlds})
    assert answer.status_code in (200, 201), answer.json

    answer = client.get('/api/system/%d/territories' % system_id)
    assert answer.status_code == 200
    assert sorted(t['position'] for t in answer.json['territories']) == [0, 1, 2]
    write('system-territories.json', answer.json, family='GalaxyFixtures')

    # Les archetypes AUTORISES, tires de l'enum : une liste recopiee dans le
    # controle du client ne prouverait que sa propre existence.
    write('archetypes.json', {'archetypes': [a.name for a in PlanetArchetype]},
          family='GalaxyFixtures')


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_galaxy_settings(client, session, base_universe):
    """
    Les reglages d'une galaxie, pour `GalaxySettingsWiringCheck`.

    Quatre reponses, une par etat que le client doit savoir lire : aux
    defauts, apres un ecart (le createur est moderateur), lue par un joueur qui
    ne modere pas, et le refus d'une valeur hors bornes — dont le client
    affiche le message tel quel.

    `settings` et `overrides` sont des objets a cles libres, que `JsonUtility`
    laisse vides sans rien dire : seul un echantillon reel prouve que le client
    les relit par un autre chemin.
    """
    from app.models.role import RoleType
    from app.models.user import User

    name = 'fixture-settings'
    answer = client.post('/api/galaxy/create', json={
        'name': name, 'sectors': 3, 'properties': {}})
    assert answer.status_code in (200, 201), answer.json

    answer = client.get('/api/galaxy/%s/settings' % name)
    assert answer.status_code == 200
    assert answer.json['can_edit'] and not answer.json['overrides']
    write('settings-default.json', answer.json, family='GalaxySettingsFixtures')

    answer = client.post('/api/galaxy/%s/settings' % name,
                         json={'settings': {'resource_gain_multiplier': 5}})
    assert answer.status_code == 200, answer.json
    answer = client.get('/api/galaxy/%s/settings' % name)
    assert answer.json['overrides'] == {'resource_gain_multiplier': 5.0}
    write('settings-overridden.json', answer.json, family='GalaxySettingsFixtures')

    answer = client.post('/api/galaxy/%s/settings' % name,
                         json={'settings': {'build_time_divider': 2000}})
    assert answer.status_code == 400, answer.json
    write('settings-refused.json', answer.json, family='GalaxySettingsFixtures')

    # Le meme joueur cesse de moderer, un autre prend la main : c'est ce que
    # voit quiconque rejoint une galaxie qu'il n'a pas creee. La route a pose
    # le role dans sa propre requete : on relit avant de le retirer.
    session.expire_all()
    user = me(session, base_universe)
    for role in user.roles:
        if role.role_type == RoleType.moderator.value and role.scope == name:
            role.deleted_at = datetime.utcnow()
    session.query(User).filter(User.username == 'admin').one() \
        .add_role(RoleType.moderator, scope=name)
    session.commit()

    answer = client.get('/api/galaxy/%s/settings' % name)
    assert answer.status_code == 200
    assert not answer.json['can_edit'] and answer.json['moderators'] == ['admin']
    write('settings-reader.json', answer.json, family='GalaxySettingsFixtures')


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_research(client, session, base_universe):
    """
    L'arbre technologique et l'etat du joueur dedans, pour
    `ResearchWiringCheck`.

    Ils dataient d'avant le retrait des couts en materiaux : le controle
    passait, mais sur un contrat que le serveur n'ecrivait plus.
    """
    tree = client.get('/api/technologies/tree')
    assert tree.status_code == 200
    assert tree.json['nodes'], "l'arbre est vide"
    write('api-tree.json', tree.json, family='ResearchFixtures')

    # Une recherche EN COURS : c'est la moitie interessante de l'etat — la
    # fiche d'un noeud en chantier porte un anneau, un compte a rebours et un
    # bouton d'annulation que rien d'autre n'exerce.
    user = me(session, base_universe)
    user.add_research(500000)
    session.commit()

    started = client.post('/api/technology/extraction')
    assert started.status_code == 200, started.json

    state = client.get('/api/technologies')
    assert state.status_code == 200
    assert state.json['pending'], "aucune recherche en cours"
    write('api-state.json', state.json, family='ResearchFixtures')

    # Des niveaux TENUS : sans eux, la recherche solo n'est comparee qu'au
    # niveau zero, ou aucun modificateur ne joue — `calcul` raccourcit les
    # durees, les reductions de cout baissent les prix, et rien ne le
    # prouverait. Offerts (`now=True`) : ce sont les effets qu'on veut, pas
    # le chemin pour les obtenir. Aucune doctrine : leurs voies n'exportent
    # pas leurs effets, le client ne peut pas les rejouer.
    from app.models.game.technologies.technology import Technology
    from app.models.game.technologies.technology_type import TechnologyType

    granted = []
    for node in tree.json['nodes']:
        if node['kind'] == 'doctrine' or node.get('tier_requirement'):
            continue
        if node.get('prerequisites') and node['name'] != 'calcul':
            continue
        tech_type = TechnologyType.get_by_name(node['name'])
        if tech_type is None:
            continue
        technology = Technology.get(user=user, type=tech_type)
        for _ in range(2 if node['name'] == 'calcul' else 1):
            if not tech_type.is_maxed(technology.level or 0):
                technology.increase(now=True)
        granted.append(node['name'])
    session.commit()
    assert 'calcul' in granted, "calcul absent : aucun reducteur de duree n'est tenu"

    held = client.get('/api/technologies')
    assert held.status_code == 200
    write('api-state-held.json', held.json, family='ResearchFixtures')


def _fleet_galaxy(client, name, points):
    """
    Une galaxie posee etoile par etoile, et ses etoiles telles que les
    liaisons les lisent.

    Les coordonnees viennent de `starlanes._coordinates`, et non des nombres
    envoyes : c'est la chaine « x_y_z » relue qui fait le graphe, et un
    arrondi a l'ecriture changerait une egalite de distance sans le dire.
    """
    from app.models.game import starlanes
    from app.models.game.system import System

    answer = client.post('/api/galaxy/create', json={
        'name': name, 'sectors': 1, 'properties': {'galaxySize': 60.0}})
    assert answer.status_code in (200, 201), answer.json
    answer = client.post('/api/galaxy/batch_initialize', json={
        'galaxy_name': name,
        'systems': [{'position': {'x': x, 'y': y, 'z': z},
                     'characteristics': {'colorBase': 'FFD27F', 'colorCell': 'A86B2C'}}
                    for (x, y, z) in points]})
    assert answer.status_code < 300, answer.json

    from app.application import db
    systems = db.session.query(System).filter(System.galaxy_name == name).order_by(System.id).all()
    assert len(systems) == len(points)
    stars = []
    for system in systems:
        x, y, z = starlanes._coordinates(system)
        stars.append({'id': system.id, 'x': x, 'y': y, 'z': z})
    return stars


def _fleet_state(fleet, reference_at):
    """
    Une flotte telle que le moteur solo la retient : le depart du voyage en
    secondes depuis `reference_at`, comme le moteur le compte en temps de jeu.
    """
    started = fleet.travel_started_at
    return {
        'id': fleet.id,
        'name': fleet.name,
        'system_id': fleet.system_id,
        'position': fleet.position,
        'orbiting_territory_id': fleet.orbiting_territory_id or 0,
        'route': fleet.route,
        'legs': fleet.legs,
        'started_at': (started - reference_at).total_seconds() if started else 0.0,
        'ships': [{'type': name, 'quantity': count}
                  for name, count in sorted(fleet.composition.items())],
    }


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_fleets(client, session, base_universe):
    """
    Les voyages des flottes, pour la parite de `SoloFleetWiringCheck`.

    Le temps est FIGE (freezegun) : un voyage se lit sur `utcnow`, et une
    reponse prise une milliseconde apres sa situation ne dirait plus le meme
    `seconds_left`. Fige, chaque reponse tombe a un instant connu, que la
    situation porte (`asked_at`, en secondes depuis `reference_at`) — le
    controle rejoue a cet instant exact, sans tolerance a deviner.

    Le joueur n'a aucune technologie de vitesse : le moteur solo n'en tient pas.
    Les reglages de galaxie restent aux defauts, ceux que le catalogue exporte.

    Chaque situation est prise AVANT l'ordre qu'elle accompagne.
    """
    from freezegun import freeze_time
    from app.models.game.fleet import Fleet

    reference_at = datetime.utcnow().replace(microsecond=0)
    user = me(session, base_universe)

    def snapshot(stars, fleets, asked_at, order):
        return {
            'reference_at': reference_at.isoformat(),
            'asked_at': asked_at,
            'technologies': {},
            'stars': stars,
            'fleets': [_fleet_state(f, reference_at) for f in fleets],
            'order': order,
        }

    with freeze_time(reference_at) as clock:
        elapsed = [0.0]

        def tick(seconds):
            clock.tick(timedelta(seconds=seconds))
            elapsed[0] += seconds

        # 1 — 2 — 3 a cinq unites, 4 au-dessus de 2 : la chaine des controles
        # purs du client, ici avec les liaisons du serveur.
        stars = _fleet_galaxy(client, 'fixture-fleets',
                              [(0.0, 0.0, 0.0), (5.0, 0.0, 0.0), (10.0, 0.0, 0.0), (5.0, 0.0, 4.0)])
        one, three = stars[0]['id'], stars[2]['id']

        answer = client.post('/api/system/%d/fleet' % one, json={
            'name': 'Fleet A', 'position': {'x': 1600.0, 'y': 0.0, 'z': 0.0}})
        assert answer.status_code < 300, answer.json
        fleet = Fleet.get(id=answer.json['id'], user=user)

        def order(name, action, destination=None, family='FleetFixtures'):
            before = snapshot(stars, [fleet], elapsed[0],
                              {'fleet': fleet.id, 'action': action, 'system_id': destination or 0})
            if action == 'travel':
                answer = client.post('/api/fleet/%d/travel' % fleet.id, json={'system_id': destination})
            elif action == 'stop':
                answer = client.delete('/api/fleet/%d/travel' % fleet.id)
            elif action == 'system':
                answer = client.get('/api/system/%d/fleets' % destination)
            else:
                answer = client.get('/api/fleet/%d' % fleet.id)
            assert answer.status_code == 200, answer.json
            write(name, answer.json, family=family, situation=before)
            return answer.json

        # Le depart : route, sauts, dates. Aucune forme n'est exigee ici : la
        # route est celle que les liaisons du serveur donnent, et c'est
        # justement ce que le client doit retrouver.
        order('fleet-travel.json', 'travel', three)

        # En vol, au milieu du second saut si la chaine passe par 2 : la
        # flotte appartient au relais franchi.
        tick(450)
        order('fleet-in-flight.json', 'read')

        # Un ordre donne en vol : le saut commence se finit avant le demi-tour.
        order('fleet-reroute.json', 'travel', one)

        # L'arret, au dernier relais franchi.
        tick(60)
        assert order('fleet-stop.json', 'stop')['travel'] is None

        # L'arrivee, relue par la liste du systeme : a l'origine, sans orbite,
        # rangee dans le systeme d'arrivee. Le rattrapage precede le filtre.
        order('fleet-depart.json', 'travel', three)
        tick(sum(fleet.legs) + 1.0)
        arrived = order('fleets-arrival.json', 'system', three)
        assert [f['id'] for f in arrived['fleets']] == [fleet.id]

        # La galaxie entiere, avec une flotte en route : celle que la carte lit.
        order('fleet-depart-again.json', 'travel', one)
        tick(100)
        before = snapshot(stars, [fleet], elapsed[0], {'fleet': fleet.id, 'action': 'galaxy', 'system_id': 0})
        answer = client.get('/api/galaxy/fixture-fleets/fleets')
        assert answer.status_code == 200
        write('fleets-galaxy.json', answer.json, family='FleetFixtures', situation=before)

        # Une egalite de distance : un carre, deux chemins de meme longueur.
        # Le serveur tranche par (distance, id) ; une autre lecture donnerait
        # l'autre chemin, et c'est ici que la parite le montre.
        square = _fleet_galaxy(client, 'fixture-fleets-tie',
                               [(0.0, 0.0, 0.0), (5.0, 0.0, 0.0), (0.0, 0.0, 5.0), (5.0, 0.0, 5.0)])
        answer = client.post('/api/system/%d/fleet' % square[0]['id'], json={'name': 'Fleet T'})
        assert answer.status_code < 300, answer.json
        fleet = Fleet.get(id=answer.json['id'], user=user)
        stars = square
        order('fleet-tie.json', 'travel', square[3]['id'])

    _dump_receivers(session, user)


COMBAT_README = """# CombatFixtures

Genere par `tests/api/game/_dump_fixtures.py` (`test_dump_combat`), depuis le
depot serveur. Ne pas ecrire a la main.

Le combat a l'arrivee d'une flotte (COMBAT-1). La regle est
`app/models/game/combat.py` (`CombatRule.resolve`), pure et sans alea : le
moteur solo (COMBAT-2) devra la porter et retrouver ces sorties A L'EGALITE.

Chaque cas porte :

* `technologies` — ce que chaque camp tient (niveaux, ou voie d'une doctrine) ;
* `input` — les deux camps tels que l'appelant les passe a `resolve` : une
  ligne par lot (`kind` ship/defense, `type`, `count`, `owner`), `attack` et
  `integrity` unitaires DEJA modifiees par la recherche (Power, Resistance),
  avant tout arrondi ;
* `result` — la sortie de `resolve` sur cette entree : lignes arrondies,
  puissance, pertes par ligne (`lost`), issue de chaque camp ;
* `report` — le rapport tel que `GET /api/combat/reports` le rend au camp qui
  arrive, apres le vrai combat joue a l'arrivee.

Le bouclier (une defense a attaque nulle, `CombatRule.absorbs`) boit les
degats AVANT toute autre ligne : ses integrites font une reserve commune, il
ne perd que les coques entieres que l'absorbe couvre, et seul ce qui depasse
la reserve passe aux autres lignes, plus petite integrite d'abord. Un camp
sans aucune attaque perd tout, bouclier compris : cette regle passe avant.

Cas : `combat-victory`, `combat-defeat`, `combat-stalemate`,
`combat-defenses` (des batteries et un bouclier seuls en face : le bouclier
boit tout, le defenseur ne perd rien), `combat-shield-breached` (soixante
croiseurs passent la reserve : le bouclier tombe, le reste abat les
batteries), `combat-targeting-precision`
(le defenseur tient `ciblage`, qui porte Power sur ses defenses ; l'attaquant
la voie `precision` de `doctrine_industrielle`, Resistance sur ses coques).
`reports.json` est la reponse entiere de l'API pour le joueur connecte,
defenseur d'un statu quo.
"""


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
@pytest.mark.usefixtures("authenticate_as_user")
def test_dump_combat(client, session, base_universe):
    """
    Les combats a l'arrivee, pour la parite du moteur solo (COMBAT-2).

    L'entree de `resolve` est relevee AVANT l'arrivee, sur les memes lignes
    que le combat lira : c'est elle que le moteur solo devra reconstruire, et
    un controle qui la devinerait ne prouverait que sa propre supposition.
    """
    from app.models.game.combat import CombatRule
    from app.models.game.combat_report import CombatParty, CombatReport
    from app.models.game.defense import DefenseType
    from app.models.game.fleet import Fleet
    from app.models.game.technologies.technology import Technology
    from app.models.game.technologies.technology_type import TechnologyType
    from tests.api.game.test_combat import arrive, rival, squadron

    def camp(fleets=(), worlds=()):
        side = ([], [])
        for fleet in fleets:
            for ship in sorted(fleet.ships, key=lambda s: s.type.name):
                if ship.count > 0:
                    CombatReport._enlist(side, 'ship', ship, fleet.user)
        for world in worlds:
            for defense in sorted(world.defenses, key=lambda d: d.type.name):
                if defense.count > 0:
                    CombatReport._enlist(side, 'defense', defense, world.user)
        return side[0]

    def fight(name, attacker, fleet, target_id, defenders, worlds=(), technologies=None):
        raw_a = camp(fleets=[fleet])
        raw_b = camp(fleets=defenders, worlds=worlds)
        arrive(session, fleet, target_id)
        Fleet.catch_up_arrivals()
        session.commit()

        result = CombatRule.resolve(raw_a, raw_b)
        party = session.query(CombatParty)\
            .filter(CombatParty.user_id == attacker.id)\
            .order_by(CombatParty.id.desc()).first()
        assert party is not None, name
        report = party.serialize
        # Le rapport du vrai combat et la regle rejouee sur l'entree relevee
        # doivent dire la meme chose : sinon l'entree n'est pas celle du combat.
        assert report['attacker']['losses'] == CombatRule.losses_by_type(result['a']), name
        assert report['defender']['losses'] == CombatRule.losses_by_type(result['b']), name
        write(name, {
            'technologies': technologies or {'attacker': {}, 'defender': {}},
            'input': {'a': raw_a, 'b': raw_b},
            'result': result,
            'report': report,
        }, family='CombatFixtures')
        return result

    # Victoire : dix chasseurs sur deux.
    a, home = rival(session, base_universe, 'raider-v', '20_1_1')
    d, target = rival(session, base_universe, 'holder-v', '21_1_1')
    held = squadron(session, target.id, d, Fighter=2)
    result = fight('combat-victory.json', a, squadron(session, home.id, a, Fighter=10),
                   target.id, [held])
    assert result['a']['outcome'] == 'victory'

    # Defaite : un chasseur sur dix — et une coque civile qui l'accompagne.
    a, home = rival(session, base_universe, 'raider-d', '20_2_1')
    d, target = rival(session, base_universe, 'holder-d', '21_2_1')
    held = squadron(session, target.id, d, Fighter=10)
    result = fight('combat-defeat.json', a,
                   squadron(session, home.id, a, Fighter=1, ColonyShip=1), target.id, [held])
    assert result['a']['outcome'] == 'defeat'

    # Defenses seules : aucune flotte en face, une batterie et un bouclier.
    a, home = rival(session, base_universe, 'raider-w', '20_3_1')
    d, target = rival(session, base_universe, 'holder-w', '21_3_1')
    world = target.territories[0]
    world.add(type=DefenseType.FlackCannon, amount=3)
    world.add(type=DefenseType.Shield, amount=1)
    session.commit()
    result = fight('combat-defenses.json', a, squadron(session, home.id, a, Fighter=6),
                   target.id, [], worlds=[world])
    # Le bouclier boit les 3 000 de degats : aucune batterie ne tombe.
    assert CombatRule.losses_by_type(result['b']) == {}, result['b']

    # Bouclier brise : soixante croiseurs (240 000) passent la reserve d'un
    # Shield (200 000), et les 40 000 restants tombent sur les batteries, les
    # plus fragiles d'abord.
    a, home = rival(session, base_universe, 'raider-b', '20_6_1')
    d, target = rival(session, base_universe, 'holder-b', '21_6_1')
    world = target.territories[0]
    world.add(type=DefenseType.FlackCannon, amount=30)
    world.add(type=DefenseType.Shield, amount=1)
    session.commit()
    result = fight('combat-shield-breached.json', a, squadron(session, home.id, a, Cruiser=60),
                   target.id, [], worlds=[world])
    assert CombatRule.losses_by_type(result['b']) == {'Shield': 1, 'FlackCannon': 20}, result['b']

    # Ciblage et precision tenus : ciblage porte sur les DEFENSES, le cas en
    # met donc dans le camp qui le tient.
    a, home = rival(session, base_universe, 'raider-p', '20_4_1')
    d, target = rival(session, base_universe, 'holder-p', '21_4_1')
    grant(session, d, ciblage=3)
    Technology.ensure(user=a)
    Technology.get(user=a, type=TechnologyType.doctrine_industrielle)\
        .increase(now=True, choice='precision')
    session.commit()
    a._modifiers = None
    d._modifiers = None
    world = target.territories[0]
    world.add(type=DefenseType.LaserArtillery, amount=4)
    session.commit()
    result = fight('combat-targeting-precision.json', a,
                   squadron(session, home.id, a, Cruiser=6), target.id, [], worlds=[world],
                   technologies={'attacker': {'doctrine_industrielle': 'precision'},
                                 'defender': {'ciblage': 3}})
    assert result['a']['lines'][0]['integrity'] > ShipType.Cruiser.value['integrity']
    assert result['b']['lines'][0]['attack'] > DefenseType.LaserArtillery.value['attack']

    # Statu quo, le joueur connecte en defenseur : la reponse entiere de l'API.
    user = me(session, base_universe)
    home_world = user.territories[0]
    held = squadron(session, home_world.system_id, user, Fighter=3)
    a, home = rival(session, base_universe, 'raider-s', '20_5_1')
    result = fight('combat-stalemate.json', a, squadron(session, home.id, a, Fighter=3),
                   home_world.system_id, [held])
    assert result['a']['outcome'] == result['b']['outcome'] == 'stalemate'
    answer = client.get('/api/combat/reports')
    assert answer.status_code == 200, answer.json
    write('reports.json', answer.json, family='CombatFixtures')

    path = os.path.join(OUT, 'CombatFixtures', 'README.md')
    with io.open(path, 'w', encoding='utf-8') as out:
        out.write(COMBAT_README)
    print('wrote %s' % path)


def _dump_receivers(session, user):
    """
    La flotte qui recoit une sortie de chantier, cas par cas : aucune, une,
    deux flottes en orbite, la flotte memorisee, puis memorisee mais partie.

    Une regle et non une route : la livraison se joue dans `update_view`, a
    une heure qu'aucun appel ne fixe. On demande donc a `receive_construction`
    lui-meme, sur un etat pose ici — et l'etat de chaque cas est celui que le
    precedent a laisse, puisqu'une flotte creee reste en orbite.
    """
    from app.models.game.fleet import Fleet

    territory = user.territories[0]
    cases = []

    def ask(name, memo=None):
        present = [f.id for f in Fleet.in_orbit_of(territory=territory, user=user)]
        known = [f.id for f in Fleet.in_system(system_id=territory.system_id, user=user)]
        chosen = Fleet.receive_construction(territory=territory, user=user, memo_fleet_id=memo)
        session.flush()
        cases.append({
            'case': name,
            'territory': territory.id,
            'in_orbit': present,
            'memo': memo or 0,
            # Zero : une flotte neuve a ete creee, aucune de celles presentes.
            'chosen': chosen.id if chosen.id in known else 0,
        })
        return chosen

    first = ask('none')
    ask('one')
    second = Fleet.create(system_id=territory.system_id, user=user,
                          orbiting_territory_id=territory.id)
    session.flush()
    ask('two')
    ask('memo', memo=second.id)
    second.set_orbit(None)
    session.flush()
    ask('memo-gone', memo=second.id)
    assert first.id != second.id
    write('receivers.json', {'cases': cases}, family='FleetFixtures')


@pytest.mark.skipif(not OUT, reason="FIXTURE_OUT absent : rien a ecrire")
def test_dump_catalog():
    """
    Le catalogue que le client solo embarque, range comme un echantillon.

    Il va sous `Tests/CatalogFixtures`, et non directement sous
    `Assets/Resources` : la forge genere dans un dossier temporaire et ne
    recopie que les familles `*Fixtures`. Ecrit a cote de `FIXTURE_OUT`, il
    atterrissait dans le dossier temporaire du systeme et n'arrivait jamais au
    client. C'est le client qui l'embarque au build (`SoloCatalogEmbedder`) ;
    dans l'editeur, il le lit ici meme. Il est ecrit
    ICI parce que c'est le seul generateur qu'on relance quand le serveur
    change — un script a part serait oublie, et le solo jouerait un arbre
    perime.

    `catalog.export` et non `write` : le texte est celui de l'export, octet
    pour octet, fin de ligne comprise.
    """
    from app.models.game import catalog

    folder = os.path.join(OUT, 'CatalogFixtures')
    if not os.path.isdir(folder):
        os.makedirs(folder)
    print('wrote %s' % catalog.export(os.path.join(folder, 'catalog.json')))
