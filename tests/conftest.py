"""Faux appartement pour essayer fire_smoke_critical_alert sans rien faire sonner.

FIRE_BLUEPRINT permet d'essayer une autre version du fichier (l'ancienne, par exemple).
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import shutil

import pytest
from homeassistant.core import CoreState, HomeAssistant, ServiceCall
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import yaml as yaml_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

REPO = pathlib.Path(__file__).parent.parent
BLUEPRINT = pathlib.Path(
    os.environ.get(
        "FIRE_BLUEPRINT",
        REPO / "blueprints/automation/lobdt/fire_smoke_critical_alert.yaml",
    )
)
PIECES = ("Cuisine", "Chambre", "Couloir")


class Appartement:
    """Trois détecteurs, deux téléphones, et le journal de tout ce qui est commandé."""

    def __init__(self, hass: HomeAssistant, freezer) -> None:
        self.hass = hass
        self.freezer = freezer
        self.debut = 0.0
        self.appels: list[tuple[float, str, dict]] = []
        self.pannes: dict[str, Exception] = {}
        self.bloques: set[str] = set()

    # --- Décor -----------------------------------------------------------
    def installer(self) -> None:
        entry = MockConfigEntry(domain="test")
        entry.add_to_hass(self.hass)
        for piece in PIECES:
            self._appareil(entry, piece)
        self._appareil(entry, "Voisins")
        for domaine, service in (
            ("siren", "turn_on"),
            ("siren", "turn_off"),
            ("notify", "send_message"),
            ("notify", "mobile_app_a"),
            ("notify", "mobile_app_b"),
            ("test", "maison"),
        ):
            self.hass.services.async_register(domaine, service, self._recevoir)
        self.hass.states.async_set("input_text.tel_a", "mobile_app_a")
        self.hass.states.async_set("input_text.tel_b", "mobile_app_b")
        self.hass.states.async_set("input_button.autotest", "unknown")
        self.hass.states.async_set("input_button.test_son", "unknown")

    def _appareil(self, entry: MockConfigEntry, piece: str) -> None:
        nom = piece.lower()
        zone = ar.async_get(self.hass).async_get_or_create(piece)
        appareil = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("test", nom)}
        )
        dr.async_get(self.hass).async_update_device(appareil.id, area_id=zone.id)
        for domaine, attributs, etat in (
            ("binary_sensor", {"device_class": "smoke"}, "off"),
            ("siren", {"available_tones": ["burglar", "fire"]}, "off"),
        ):
            entite = er.async_get(self.hass).async_get_or_create(
                domaine, "test", nom, suggested_object_id=nom, device_id=appareil.id
            )
            self.hass.states.async_set(entite.entity_id, etat, attributs)

    async def _recevoir(self, appel: ServiceCall) -> None:
        nom = f"{appel.domain}.{appel.service}"
        cibles = appel.data.get("entity_id", [])
        cibles = [cibles] if isinstance(cibles, str) else cibles
        self.appels.append((self.minute, nom, dict(appel.data)))
        if nom in self.bloques:
            await asyncio.Event().wait()
        for cle in (nom, *cibles):
            if cle in self.pannes:
                raise self.pannes[cle]

    async def demarrer(self, **reglages) -> None:
        dossier = pathlib.Path(self.hass.config.config_dir)
        cible = dossier / "blueprints/automation/lobdt/fire.yaml"
        cible.parent.mkdir(parents=True)
        shutil.copy(BLUEPRINT, cible)
        voulus = {
            "smoke_detector_devices": [f"binary_sensor.{p.lower()}" for p in PIECES],
            "alarm__notify_devices": ["notify.a", "notify.b", "notify.mail"],
            "critical_push_service_1": "input_text.tel_a",
            "critical_push_notify_entity_1": "notify.a",
            "critical_push_service_2": "input_text.tel_b",
            "critical_push_notify_entity_2": "notify.b",
            "allalarm__notify_button_mutealarm": "Couper",
            "allalarm__action": [
                {
                    "action": "test.maison",
                    "data": {
                        "pieces": "{{ pieces | default('') }}",
                        "premier": "{{ repeat.first | default(true) }}",
                    },
                }
            ],
            # Champs de la version 1 seulement.
            "test_start_trigger": "input_button.autotest",
            "sound_test_trigger": "input_button.test_son",
            "test__notify_device": "aucun",
            "firstalarm__waittimeout_seconds": 30,
            **reglages,
        }
        connus = _champs(yaml_util.load_yaml_dict(cible)["blueprint"]["input"])
        assert await async_setup_component(
            self.hass,
            "automation",
            {
                "automation": {
                    "id": "feu",
                    "alias": "feu",
                    "use_blueprint": {
                        "path": "lobdt/fire.yaml",
                        "input": {k: v for k, v in voulus.items() if k in connus},
                    },
                }
            },
        )
        await self.hass.async_block_till_done()
        assert self.hass.states.get("automation.feu").state == "on"
        self.debut = self.hass.loop.time()

    # --- Événements ------------------------------------------------------
    def detecteur(self, piece: str, etat: str) -> None:
        self.hass.states.async_set(
            f"binary_sensor.{piece.lower()}", etat, {"device_class": "smoke"}
        )

    async def attendre(self, secondes: int, pas: int = 5) -> None:
        for _ in range(0, secondes, pas):
            await self._souffler()
            self.freezer.tick(pas)
            async_fire_time_changed(self.hass)
            await self._souffler()

    async def _souffler(self) -> None:
        # Pas async_block_till_done : un service bloqué ne se terminerait jamais.
        for _ in range(60):
            await asyncio.sleep(0)

    async def couper(self, telephone: str = "a") -> None:
        """Appuie sur le bouton « Couper » de la dernière alerte reçue."""
        actions = self.recus(telephone)[-1][1]["data"]["actions"]
        action = next(a["action"] for a in actions if a["title"] == "Couper")
        await self.appuyer(action)

    async def appuyer(self, action: str) -> None:
        self.hass.bus.async_fire("mobile_app_notification_action", {"action": action})
        await self._souffler()

    async def balayer(self) -> None:
        """Une personne balaie la notification sans rien choisir."""
        self.hass.bus.async_fire(
            "mobile_app_notification_cleared", {"tag": "smoke-detector-alarm"}
        )
        await self._souffler()

    # --- Lecture du journal ----------------------------------------------
    @property
    def minute(self) -> float:
        return (self.hass.loop.time() - self.debut) / 60

    def commandes(self, nom: str, depuis: float = 0) -> list[tuple[float, dict]]:
        return [(m, d) for m, n, d in self.appels if n == nom and m >= depuis]

    def recus(self, telephone: str, depuis: float = 0) -> list[tuple[float, dict]]:
        """Alertes critiques qui proposent de couper la sirène."""
        return [
            (m, d)
            for m, d in self.commandes(f"notify.mobile_app_{telephone}", depuis)
            if any(a["title"] == "Couper" for a in d["data"].get("actions", []))
            and d["data"]["push"]["sound"]["critical"] == 1
        ]

    def sirenes(self, service: str, depuis: float = 0) -> set[str]:
        trouvees: set[str] = set()
        for _, donnees in self.commandes(f"siren.{service}", depuis):
            cibles = donnees["entity_id"]
            trouvees |= {cibles} if isinstance(cibles, str) else set(cibles)
        return trouvees


def _champs(entrees: dict) -> set[str]:
    champs: set[str] = set()
    for nom, contenu in entrees.items():
        if contenu and "input" in contenu:
            champs |= _champs(contenu["input"])
        else:
            champs.add(nom)
    return champs


@pytest.fixture
async def appart(hass: HomeAssistant, freezer, tmp_path):
    hass.config.config_dir = str(tmp_path)
    appartement = Appartement(hass, freezer)
    appartement.installer()
    yield appartement
    await hass.services.async_call("automation", "turn_off", {"entity_id": "all"})
    await appartement._souffler()


@pytest.fixture
def au_demarrage(hass: HomeAssistant, freezer):
    """Home Assistant en train de démarrer ; rend la fonction qui finit le démarrage."""
    hass.set_state(CoreState.not_running)

    async def finir() -> None:
        # Pas de simple « await » : le démarrage attend les tâches en cours, et une
        # alarme en cours ne se termine pas.
        demarrage = asyncio.ensure_future(hass.async_start())
        for _ in range(600):
            await asyncio.sleep(0)
            if demarrage.done():
                break
            freezer.tick(0.5)
            async_fire_time_changed(hass)
        await demarrage
        assert hass.state is CoreState.running

    return finir
