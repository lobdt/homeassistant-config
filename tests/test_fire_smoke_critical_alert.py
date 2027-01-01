"""Ce que l'alarme incendie doit faire, quoi qu'il tombe en panne autour d'elle."""

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import yaml as yaml_util

from .conftest import BLUEPRINT


def plus_long_silence(alertes: list, fin: float) -> float:
    minutes = [m for m, _ in alertes] + [fin]
    return max(b - a for a, b in zip(minutes, minutes[1:], strict=False))


# --- Un vrai feu ---------------------------------------------------------


async def test_alerte_immediate(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(10)
    for telephone in "ab":
        assert appart.recus(telephone), f"téléphone {telephone} : rien après 10 s"
        assert "Cuisine" in appart.recus(telephone)[0][1]["title"]
    assert "notify.mail" in appart.commandes("notify.send_message")[0][1]["entity_id"]
    assert appart.sirenes("turn_on") == {"siren.chambre", "siren.couloir"}


async def test_feu_de_30_minutes_sans_reponse(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(30 * 60)
    for telephone in "ab":
        alertes = appart.recus(telephone)
        assert len([m for m, _ in alertes if m <= 5]) >= 9, "moins d'un rappel par 30 s"
        assert plus_long_silence(alertes, 30) <= 2.2, "plus de 2 min de silence"
    # Une sirène Frient s'arrête seule après 240 s : elle doit être relancée.
    assert plus_long_silence(appart.commandes("siren.turn_on"), 30) <= 4


async def test_sirene_a_fond_et_sans_trou(appart) -> None:
    """Sans réglage, Zigbee2MQTT ne fait sonner que 10 s, à volume moyen."""
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(12 * 60)
    ordres = appart.commandes("siren.turn_on")
    for _, ordre in ordres:
        assert ordre["tone"] == "burglar", "seul son garanti par la fiche du SMSZB-120"
        assert ordre["volume_level"] == 1
    assert plus_long_silence(ordres, 12) * 60 < ordres[0][1]["duration"] <= 240


async def test_deuxieme_piece_annoncee_tout_de_suite(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(10 * 60 + 40)
    avant = appart.minute
    appart.detecteur("Chambre", "on")
    await appart.attendre(10)
    nouvelles = appart.recus("a", avant)
    assert nouvelles, "la deuxième pièce attend le prochain rappel"
    assert "Cuisine" in nouvelles[0][1]["title"]
    assert "Chambre" in nouvelles[0][1]["title"]


async def test_la_maison_reagit_a_chaque_rappel(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(3 * 60)
    reactions = [d for _, d in appart.commandes("test.maison")]
    assert len(reactions) >= 5
    assert [d["premier"] for d in reactions[:3]] == [True, False, False]
    assert reactions[0]["pieces"] == "Cuisine"


async def test_fin_du_feu(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(6 * 60)
    fin = appart.minute
    appart.detecteur("Cuisine", "off")
    await appart.attendre(10 * 60)
    assert not appart.recus("a", fin + 0.1), "rappels après la fin"
    assert {"siren.chambre", "siren.couloir"} <= appart.sirenes("turn_off", fin)
    message = appart.commandes("notify.mobile_app_a", fin)[-1][1]
    assert message["data"]["tag"] == "smoke-detector-alarm", "l'alerte reste affichée"
    assert appart.hass.states.get("automation.feu").attributes["current"] == 0
    # Et un second feu doit réveiller l'alarme.
    second = appart.minute
    appart.detecteur("Couloir", "on")
    await appart.attendre(10)
    assert appart.recus("a", second)


# --- Quelqu'un répond ----------------------------------------------------


async def test_balayer_une_notification_n_arrete_rien(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(60)
    for _ in range(8):
        await appart.balayer()
        await appart.attendre(10)
    depuis = appart.minute
    await appart.attendre(5 * 60)
    for telephone in "ab":
        assert len(appart.recus(telephone, depuis)) >= 2


async def test_fausse_alerte_coupee_par_une_personne(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(60)
    coupe = appart.minute
    await appart.couper("a")
    await appart.attendre(5 * 60)
    for telephone in "ab":
        assert not appart.recus(telephone, coupe + 0.01), "rappel après la coupure"
    assert {"siren.cuisine", "siren.chambre", "siren.couloir"} <= appart.sirenes(
        "turn_off", coupe
    )
    assert not appart.sirenes("turn_on", coupe + 0.01)
    # L'autre personne apprend que l'alarme a été coupée.
    assert appart.commandes("notify.mobile_app_b", coupe)
    appart.detecteur("Cuisine", "off")
    await appart.attendre(20 * 60)
    assert not appart.recus("a", coupe + 0.01)


async def test_coupee_mais_le_feu_continue(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(60)
    coupe = appart.minute
    await appart.couper()
    await appart.attendre(11 * 60)
    reprises = appart.recus("b", coupe + 0.01)
    assert reprises, "le détecteur est toujours déclenché et l'alarme se tait"
    assert reprises[0][0] - coupe >= 9.9, "la coupure ne tient pas 10 minutes"


async def test_coupee_puis_une_autre_piece_brule(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(60)
    await appart.couper()
    await appart.attendre(60)
    avant = appart.minute
    appart.detecteur("Chambre", "on")
    await appart.attendre(15)
    assert appart.recus("a", avant), "la coupure de la cuisine a étouffé la chambre"


async def test_vieux_bouton_couper_sans_alarme(appart) -> None:
    await appart.demarrer()
    await appart.appuyer("FIRE_ALARM_MUTE")
    await appart.attendre(60)
    assert not appart.recus("a")
    assert not appart.sirenes("turn_on")
    appart.detecteur("Cuisine", "on")
    await appart.attendre(10)
    assert appart.recus("a")


# --- Quelque chose tombe en panne ----------------------------------------


async def test_detecteur_brule_et_ne_repond_plus(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(60)
    appart.detecteur("Cuisine", "unavailable")
    depuis = appart.minute
    await appart.attendre(10 * 60)
    assert len(appart.recus("a", depuis)) >= 5, "un détecteur muet passe pour éteint"


async def test_home_assistant_redemarre_pendant_le_feu(appart, au_demarrage) -> None:
    appart.detecteur("Cuisine", "on")
    await appart.demarrer()
    await au_demarrage()
    await appart.attendre(10)
    assert appart.recus("a"), "l'alarme ne reprend pas après un redémarrage"


async def test_redemarrage_ordinaire(appart, au_demarrage) -> None:
    for piece in ("Cuisine", "Chambre", "Couloir"):
        appart.detecteur(piece, "unavailable")
    await appart.demarrer()
    await au_demarrage()
    await appart.attendre(30)
    for piece in ("Cuisine", "Chambre", "Couloir"):
        appart.detecteur(piece, "off")
    await appart.attendre(60)
    assert not appart.appels, "quelque chose est parti sans feu"


@pytest.mark.parametrize("panne", [HomeAssistantError("Zigbee"), TimeoutError("Zigbee")])
async def test_sirene_en_panne(appart, panne) -> None:
    appart.pannes["siren.chambre"] = panne
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(5 * 60)
    for telephone in "ab":
        assert len(appart.recus(telephone)) >= 8


async def test_sirene_en_panne_n_empeche_pas_les_autres(appart) -> None:
    appart.pannes["siren.chambre"] = HomeAssistantError("Zigbee")
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(60)
    assert "siren.couloir" in appart.sirenes("turn_on")
    coupe = appart.minute
    await appart.couper()
    await appart.attendre(10)
    assert "siren.couloir" in appart.sirenes("turn_off", coupe)
    assert not appart.recus("a", coupe + 0.01)


async def test_telephone_change(appart) -> None:
    """Le nom gardé pour le téléphone A n'existe plus."""
    appart.hass.states.async_set("input_text.tel_a", "mobile_app_ancien")
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(5 * 60)
    assert len(appart.recus("b")) >= 8, "le téléphone B n'est plus prévenu"
    assert "notify.a" in appart.commandes("notify.send_message")[0][1]["entity_id"], (
        "la personne A n'est prévenue par aucune voie"
    )
    assert appart.sirenes("turn_on")


@pytest.mark.parametrize("service", ["notify.send_message", "test.maison"])
async def test_service_qui_ne_repond_jamais(appart, service) -> None:
    """Serveur mail muet, ou réaction de la maison bloquée."""
    appart.bloques.add(service)
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(5 * 60)
    for telephone in "ab":
        assert len(appart.recus(telephone)) >= 8
    coupe = appart.minute
    await appart.couper()
    await appart.attendre(60)
    assert not appart.recus("a", coupe + 0.01)


async def test_reaction_de_la_maison_en_panne(appart) -> None:
    appart.pannes["test.maison"] = ValueError("bogue")
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(5 * 60)
    assert len(appart.recus("a")) >= 8
    assert appart.sirenes("turn_on")


# --- Garde-fous ----------------------------------------------------------


async def test_jamais_la_sirene_d_un_autre_appareil(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(3 * 60)
    await appart.couper()
    await appart.attendre(60)
    touchees = appart.sirenes("turn_on") | appart.sirenes("turn_off")
    assert "siren.voisins" not in touchees


async def test_declenchement_d_une_seconde_ignore(appart) -> None:
    await appart.demarrer()
    appart.detecteur("Cuisine", "on")
    await appart.attendre(2, pas=1)
    appart.detecteur("Cuisine", "off")
    await appart.attendre(60)
    assert not appart.appels


async def test_import_dans_home_assistant_sans_perte() -> None:
    """HA réécrit le fichier à l'import : le résultat doit être identique."""
    contenu = yaml_util.load_yaml_dict(BLUEPRINT)
    assert yaml_util.parse_yaml(yaml_util.dump(contenu)) == contenu
