# -*- coding: utf-8 -*-

"""
La regle du combat : deux camps entrent, deux camps sortent, et rien d'autre.

Une classe PURE. Elle n'importe ni la base, ni un generateur aleatoire, ni
l'horloge : le moteur solo (COMBAT-2) doit la porter en C# et retrouver le
meme resultat a l'egalite pres, sur les echantillons `CombatFixtures`. Tout ce
qui depend d'un joueur — sa recherche, ses flottes, ses defenses — est resolu
par l'appelant (`app/models/game/combat_report.py`) avant d'entrer ici.

Un camp est une liste de lignes, chacune un dict :

    {'kind': 'ship' | 'defense', 'type': nom, 'count': n,
     'attack': attaque unitaire, 'integrity': integrite unitaire,
     'owner': identifiant du proprietaire (lu par personne ici)}

`attack` et `integrity` sont deja modifiees par la recherche : `Power`
(ciblage, IA tactique) sur l'attaque, `Resistance` (doctrine precision,
alliages) sur l'integrite. Il n'y a pas de statistique de toucher : la
« precision » d'une arme est ce que ces deux modificateurs en disent.

Un seul engagement, simultane, sans round montre ni horloge :

  * la puissance d'un camp est la somme des `attack × count` ;
  * chaque camp encaisse toute la puissance de l'autre ;
  * les pertes se retirent en coques ENTIERES, de la plus petite integrite a
    la plus grande — tant que les degats restants couvrent l'integrite
    entiere d'une coque. Ce qui ne la couvre pas est perdu : il n'y a pas de
    demi-coque, et rien ne se reporte a un engagement suivant ;
  * le BOUCLIER boit les degats AVANT tout le reste. Une ligne absorbante est
    une defense a attaque nulle (`absorbs`) — aujourd'hui le seul Shield. Ses
    integrites mises en commun font une reserve ; les degats y sont pris
    d'abord, et seul ce qui la depasse atteint les autres lignes, dans l'ordre
    ci-dessus. Le bouclier couvre tout son camp, flottes a quai comprises.
    Il ne perd que les coques entieres que l'absorbe couvre, la plus petite
    integrite d'abord : entame sans etre brise, il a quand meme bu ses degats
    — c'est son role, pas un report d'un engagement a l'autre. Brise (les
    degats atteignent la reserve), il tombe en entier et seul l'excedent
    passe aux batteries : a l'egalite exacte, le bouclier tombe et rien
    d'autre. Sans cette regle il etait la coque la plus solide du camp,
    donc la derniere touchee : les batteries tombaient comme s'il
    n'existait pas.
    Le critere est structurel, pas un nom : une future defense CIVILE a
    attaque nulle deviendrait absorbante a tort. Il suppose aussi qu'aucun
    modificateur `Power` ne rend positive une attaque nulle (l'application
    est multiplicative) ;
  * un camp sans aucune attaque qui affronte une attaque non nulle perd TOUT.
    Une flotte civile ne s'echappe pas d'une presence armee : elle n'a rien
    pour l'occuper pendant qu'elle fuit. Cette regle passe AVANT le bouclier :
    un Shield seul n'a rien a proteger, et tombe.

Calcul en entiers : les valeurs unitaires sont arrondies une seule fois, a
l'entree. Un flottant qui roulerait d'une ligne a l'autre ferait diverger le
portage C# sur une coque de difference.

L'issue se lit du point de vue de chaque camp, sur ce qui lui reste d'ARME
(une ligne survivante a l'attaque non nulle) :

  * victoire — il lui reste de l'arme, l'adversaire n'en a plus ;
  * defaite  — il n'en a plus, l'adversaire si ;
  * statu quo — les deux en gardent, ou aucun des deux.
"""

VICTORY = 'victory'
DEFEAT = 'defeat'
STALEMATE = 'stalemate'


class CombatRule(object):

    @staticmethod
    def normalize(camp):
        """
        Les lignes d'un camp, en entiers, les lignes vides ecartees.

        L'arrondi se fait ici et nulle part ailleurs : c'est l'unique endroit
        ou un flottant devient la valeur du combat.
        """
        lines = []
        for line in camp:
            count = int(line.get('count') or 0)
            if count <= 0:
                continue
            lines.append({
                'kind': line.get('kind', 'ship'),
                'type': line['type'],
                'owner': line.get('owner'),
                'count': count,
                'attack': max(0, int(round(line.get('attack') or 0))),
                # Une integrite nulle ferait une coque que tout detruit et que
                # la boucle des pertes compterait sans fin : un plancher a un.
                'integrity': max(1, int(round(line.get('integrity') or 0))),
            })
        return lines

    @staticmethod
    def power(lines):
        return sum(line['attack'] * line['count'] for line in lines)

    @staticmethod
    def absorbs(line):
        """Une ligne qui boit les degats avant les autres : une defense qui ne tire pas."""
        return line['kind'] == 'defense' and line['attack'] == 0

    @classmethod
    def losses(cls, lines, damage):
        """
        Les coques perdues par ligne, dans l'ordre des lignes recues.

        D'abord la reserve des boucliers, puis les autres lignes sur ce qui la
        depasse. `lost` reste aligne sur `lines` : l'appelant ne sait pas
        qu'il y a deux passes.
        """
        lost = [0] * len(lines)
        shields = [i for i, line in enumerate(lines) if cls.absorbs(line)]
        others = [i for i, line in enumerate(lines) if not cls.absorbs(line)]
        reserve = sum(lines[i]['integrity'] * lines[i]['count'] for i in shields)
        absorbed = min(damage, reserve)
        cls._whole_hulls(lines, shields, absorbed, lost)
        cls._whole_hulls(lines, others, damage - absorbed, lost)
        return lost

    @staticmethod
    def _whole_hulls(lines, indices, damage, lost):
        """
        Retire de `indices` les coques entieres que `damage` couvre, dans `lost`.

        Plus petite integrite d'abord ; a egalite, l'ordre des lignes, que
        l'appelant rend deterministe. On s'arrete a la premiere ligne dont une
        coque entiere n'est plus couverte : les suivantes sont au moins aussi
        solides, aucune ne tomberait.
        """
        order = sorted(indices, key=lambda i: (lines[i]['integrity'], i))
        left = damage
        for index in order:
            line = lines[index]
            killed = min(line['count'], left // line['integrity'])
            lost[index] = killed
            left -= killed * line['integrity']
            if killed < line['count']:
                break

    @staticmethod
    def armed(lines, lost):
        return any(line['attack'] > 0 and line['count'] - dead > 0
                   for line, dead in zip(lines, lost))

    @classmethod
    def outcome(cls, own_armed, other_armed):
        if own_armed and not other_armed:
            return VICTORY
        if other_armed and not own_armed:
            return DEFEAT
        return STALEMATE

    @classmethod
    def resolve(cls, camp_a, camp_b):
        """
        Resout un engagement.

        Rend `fought` faux quand aucun des deux camps n'a d'attaque : deux
        presences sans arme se croisent sans rien se faire. Sinon, pour chaque
        camp : ses lignes normalisees, la puissance qu'il a portee, les pertes
        par ligne (`lost`, aligne sur `lines`) et son issue.
        """
        a = cls.normalize(camp_a)
        b = cls.normalize(camp_b)
        power_a = cls.power(a)
        power_b = cls.power(b)

        if power_a == 0 and power_b == 0:
            return {
                'fought': False,
                'a': cls._side(a, 0, [0] * len(a), STALEMATE),
                'b': cls._side(b, 0, [0] * len(b), STALEMATE),
            }

        lost_a = ([line['count'] for line in a] if power_a == 0
                  else cls.losses(a, power_b))
        lost_b = ([line['count'] for line in b] if power_b == 0
                  else cls.losses(b, power_a))

        armed_a = cls.armed(a, lost_a)
        armed_b = cls.armed(b, lost_b)
        return {
            'fought': True,
            'a': cls._side(a, power_a, lost_a, cls.outcome(armed_a, armed_b)),
            'b': cls._side(b, power_b, lost_b, cls.outcome(armed_b, armed_a)),
        }

    @staticmethod
    def _side(lines, power, lost, outcome):
        return {
            'lines': lines,
            'power': power,
            'lost': lost,
            'outcome': outcome,
        }

    @staticmethod
    def losses_by_type(side):
        """Les pertes d'un camp, sommees par type — ce que lit un rapport."""
        totals = {}
        for line, dead in zip(side['lines'], side['lost']):
            if dead:
                totals[line['type']] = totals.get(line['type'], 0) + dead
        return totals
