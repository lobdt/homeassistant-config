"""Ce que threshold_alert doit dire d'un capteur en alerte, en panne ou muet.

THRESHOLD_BLUEPRINT permet d'essayer une autre version du fichier (l'ancienne, par exemple).
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import shutil

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.setup import async_setup_component
from homeassistant.util import yaml as yaml_util
from pytest_homeassistant.common import async_fire_time_changed

REPO = pathlib.Path(__file__).parent.parent
BLUEPRINT = pathlib.Path(
    os.environ.get(
        "THRESHOLD_BLUEPRINT",
        REPO / "blueprints/automation/lobdt/threshold_alert.yaml",
    )
)
DEFAUT = "binary_sensor.defaut"
TEMPERATURE = "sensor.temperature"
MINUTE = 60
HEURE = 60 * MINUTE

DETECTEUR = {
    "state_entity": [DEFAUT],
    "age_entity": [TEMPERATURE],
    "confirmation_delay": {"seconds": 10},
    "repeat_interval": {"hours": 24},
    "max_age_minutes": 25 * 60,
}


class Banc:
    """Une instance du blueprint et le journal des notifications."""

    def __init__(self, hass: HomeAssistant, freezer) -> None:
        self.hass = hass
        self.freezer = freezer
        self.messages: list[tuple[float, str]] = []
        self.telephones: list[dict] = []
        self.pendant_envoi = lambda: None
        hass.services.async_register("notify", "send_message", self._recevoir)
        hass.services.async_register("notify", "foyer", self._sonner)

    async def _recevoir(self, appel: ServiceCall) -> None:
        assert set(appel.data["entity_id"]) == {"notify.a", "notify.b"}
        self.messages.append((self.heure, appel.data["title"]))
        self.pendant_envoi()

    async def _sonner(self, appel: ServiceCall) -> None:
        self.telephones.append(dict(appel.data))

    @property
    def heure(self) -> float:
        return (self.freezer.time_to_freeze - self.origine).total_seconds() / HEURE

    async def demarrer(self, **reglages) -> None:
        cible = pathlib.Path(self.hass.config.config_dir)
        cible = cible / "blueprints/automation/lobdt/seuil.yaml"
        cible.parent.mkdir(parents=True)
        shutil.copy(BLUEPRINT, cible)
        self.origine = self.freezer.time_to_freeze
        voulus = {
            "notify_entity": ["notify.a", "notify.b"],
            "alert_title": "alerte",
            "alert_message": "alerte",
            "resolved_title": "fini",
            "resolved_message": "fini",
            "watchdog_title": "muet",
            "watchdog_message": "muet",
            **reglages,
        }
        connus = set()
        for section in yaml_util.load_yaml_dict(cible)["blueprint"]["input"].values():
            connus |= set(section["input"])
        assert await async_setup_component(
            self.hass,
            "automation",
            {
                "automation": {
                    "alias": "seuil",
                    "use_blueprint": {
                        "path": "lobdt/seuil.yaml",
                        "input": {k: v for k, v in voulus.items() if k in connus},
                    },
                }
            },
        )
        await self.hass.async_block_till_done()
        assert self.hass.states.get("automation.seuil").state == "on"

    def etat(self, entite: str, valeur: str) -> None:
        self.hass.states.async_set(entite, valeur)

    async def attendre(self, secondes: int, pas: int = 5 * MINUTE, vivant=()) -> None:
        """Laisse passer le temps ; les entités vivantes changent toutes les heures."""
        for ecoule in range(pas, secondes + pas, pas):
            self.freezer.tick(pas)
            if ecoule % HEURE == 0:
                for entite in vivant:
                    self.etat(entite, str(20 + ecoule // HEURE % 5))
            async_fire_time_changed(self.hass)
            await self._souffler()

    async def _souffler(self) -> None:
        # Pas async_block_till_done : une alerte en cours ne se termine pas.
        for _ in range(30):
            await asyncio.sleep(0)

    def recus(self, titre: str) -> list[float]:
        return [round(h, 1) for h, t in self.messages if t == titre]


@pytest.fixture(autouse=True, params=["12:00:14", "12:11:14"])
def depart(request, freezer) -> None:
    """Départ fixe. Le premier fait tomber un contrôle pile sur la limite d'âge."""
    freezer.move_to(f"2027-01-02 {request.param}")


@pytest.fixture
async def banc(hass: HomeAssistant, freezer, tmp_path):
    hass.config.config_dir = str(tmp_path)
    banc = Banc(hass, freezer)
    banc.etat(DEFAUT, "off")
    banc.etat(TEMPERATURE, "22")
    yield banc
    await hass.services.async_call(
        "automation", "turn_off", {"entity_id": "all"}
    )
    await banc._souffler()


# --- Détecteur : défaut d'un côté, âge de la température de l'autre --------


async def test_detecteur_vivant_ne_dit_rien(banc) -> None:
    """L'entité « défaut » ne bouge pas pendant des semaines : ce n'est pas une panne."""
    await banc.demarrer(**DETECTEUR)
    await banc.attendre(72 * HEURE, vivant=[TEMPERATURE])
    assert banc.messages == []


async def test_detecteur_muet(banc) -> None:
    await banc.demarrer(**DETECTEUR)
    await banc.attendre(10 * HEURE, vivant=[TEMPERATURE])
    await banc.attendre(52 * HEURE)
    muet = banc.recus("muet")
    assert len(muet) == 2, "une fois, puis un seul rappel par jour"
    assert 35 <= muet[0] <= 35.6
    assert 59 <= muet[1] <= 59.6
    assert banc.recus("alerte") == []


async def test_detecteur_en_defaut(banc) -> None:
    await banc.demarrer(**DETECTEUR)
    banc.etat(DEFAUT, "on")
    await banc.attendre(1 * MINUTE, pas=10)
    assert len(banc.recus("alerte")) == 1
    await banc.attendre(25 * HEURE, vivant=[TEMPERATURE])
    assert len(banc.recus("alerte")) == 2, "rappel quotidien"
    banc.etat(DEFAUT, "off")
    await banc.attendre(1 * MINUTE, pas=10)
    assert len(banc.recus("fini")) == 1
    assert banc.recus("muet") == []


async def test_muet_pendant_un_defaut(banc) -> None:
    await banc.demarrer(**DETECTEUR)
    banc.etat(DEFAUT, "on")
    await banc.attendre(27 * HEURE)
    assert len(banc.recus("muet")) == 1


async def test_zigbee2mqtt_arrete(banc) -> None:
    await banc.demarrer(**DETECTEUR)
    for entite in (DEFAUT, TEMPERATURE):
        banc.etat(entite, "unavailable")
    await banc.attendre(10 * MINUTE, pas=30)
    assert len(banc.recus("muet")) == 1


async def test_redemarrage_de_zigbee2mqtt(banc) -> None:
    await banc.demarrer(**DETECTEUR)
    for entite in (DEFAUT, TEMPERATURE):
        banc.etat(entite, "unavailable")
    await banc.attendre(2 * MINUTE, pas=30)
    banc.etat(DEFAUT, "off")
    banc.etat(TEMPERATURE, "22")
    await banc.attendre(20 * MINUTE, pas=30)
    assert banc.messages == []


# --- Champ laissé vide : comme avant ---------------------------------------


async def test_sans_champ_capteur_numerique_muet(banc) -> None:
    await banc.demarrer(numeric_entity=[TEMPERATURE], numeric_above=30, max_age_minutes=60)
    await banc.attendre(5 * HEURE, vivant=[TEMPERATURE])
    assert banc.messages == []
    await banc.attendre(26 * HEURE)
    assert len(banc.recus("muet")) == 2


async def test_sans_champ_capteur_d_etat_muet(banc) -> None:
    await banc.demarrer(state_entity=DEFAUT, max_age_minutes=25 * 60)
    await banc.attendre(27 * HEURE, vivant=[TEMPERATURE])
    assert len(banc.recus("muet")) == 1


async def test_sans_champ_alerte_rappel_et_fin(banc) -> None:
    await banc.demarrer(
        numeric_entity=TEMPERATURE,
        numeric_above=30,
        confirmation_delay={"minutes": 10},
        repeat_interval={"minutes": 15},
    )
    banc.etat(TEMPERATURE, "35")
    await banc.attendre(9 * MINUTE, pas=30)
    assert banc.messages == []
    await banc.attendre(32 * MINUTE, pas=30)
    assert len(banc.recus("alerte")) == 3
    banc.etat(TEMPERATURE, "20")
    await banc.attendre(1 * MINUTE, pas=30)
    assert len(banc.recus("fini")) == 1


async def test_surveillance_desactivee(banc) -> None:
    await banc.demarrer(state_entity=[DEFAUT], age_entity=[TEMPERATURE], max_age_minutes=0)
    await banc.attendre(30 * HEURE)
    assert banc.messages == []


@pytest.mark.parametrize(
    ("champ", "rechargee"), [([TEMPERATURE], TEMPERATURE), ([], DEFAUT)]
)
async def test_auto_reparation(banc, champ, rechargee) -> None:
    recharges = []

    async def recharger(appel: ServiceCall) -> None:
        recharges.append(appel.data["entity_id"])

    banc.hass.services.async_register("homeassistant", "reload_config_entry", recharger)
    await banc.demarrer(
        state_entity=[DEFAUT],
        age_entity=champ,
        max_age_minutes=25 * 60,
        auto_reload_integration=True,
    )
    await banc.attendre(22 * HEURE)
    assert recharges == [[rechargee]]


# --- Téléphones : un service à part, seul à porter l'alerte critique --------

CRITIQUE = {"sound": {"name": "default", "critical": 1, "volume": 1.0}}


@pytest.mark.parametrize("critique", [True, False])
async def test_telephones(banc, critique) -> None:
    """Critique pour l'alerte et ses rappels, jamais pour la fin."""
    await banc.demarrer(
        state_entity=[DEFAUT],
        notify_service="notify.foyer",
        critical_alert=critique,
        confirmation_delay={"seconds": 10},
        repeat_interval={"minutes": 15},
    )
    banc.etat(DEFAUT, "on")
    await banc.attendre(16 * MINUTE, pas=10)
    banc.etat(DEFAUT, "off")
    await banc.attendre(1 * MINUTE, pas=10)
    assert [a["title"] for a in banc.telephones] == ["alerte", "alerte", "fini"]
    for alerte in banc.telephones[:2]:
        assert alerte["data"].get("push") == (CRITIQUE if critique else None)
        assert ("actions" in alerte["data"]) is critique
    assert "data" not in banc.telephones[2]
    assert [t for _, t in banc.messages] == ["alerte", "alerte", "fini"]


async def test_telephones_seuls(banc) -> None:
    await banc.demarrer(**DETECTEUR, notify_entity=[], notify_service="notify.foyer")
    banc.etat(DEFAUT, "unavailable")
    await banc.attendre(10 * MINUTE, pas=30)
    assert [a["title"] for a in banc.telephones] == ["muet"]
    assert banc.messages == []


async def test_sans_rappel(banc) -> None:
    await banc.demarrer(
        state_entity=[DEFAUT],
        confirmation_delay={"seconds": 10},
        repeat_interval={"minutes": 0},
    )
    banc.etat(DEFAUT, "on")
    await banc.attendre(26 * HEURE)
    banc.etat(DEFAUT, "off")
    await banc.attendre(1 * MINUTE, pas=10)
    assert [t for _, t in banc.messages] == ["alerte", "fini"]


async def test_alerte_finie_pendant_l_envoi(banc) -> None:
    """Le retour à la normale n'attend pas le rappel suivant."""
    await banc.demarrer(**DETECTEUR)
    banc.pendant_envoi = lambda: banc.etat(DEFAUT, "off")
    banc.etat(DEFAUT, "on")
    await banc.attendre(1 * MINUTE, pas=10)
    assert [t for _, t in banc.messages] == ["alerte", "fini"]
