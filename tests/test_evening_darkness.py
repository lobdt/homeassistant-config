"""Quand evening_darkness doit partir, et quand il doit se taire.

Lieu, date et courbe de lumière sont inventés.
"""

from __future__ import annotations

import pathlib
import shutil
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from astral import Observer
from astral.sun import elevation
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    mock_restore_cache,
)

BLUEPRINT = (
    pathlib.Path(__file__).parent.parent
    / "blueprints/automation/lobdt/evening_darkness.yaml"
)
FUSEAU = ZoneInfo("Europe/Berlin")
LIEU = Observer(latitude=50, longitude=10)
LUX = "sensor.lumiere"
AUTOMATISATION = "automation.soir"
PAS = 30


def h(heure: int, minute: int = 0, jour: int = 10) -> datetime:
    return datetime(2026, 2, jour, heure, minute, tzinfo=FUSEAU)


def hauteur(quand: datetime) -> float:
    return elevation(LIEU, quand)


def passe(seuil: float, jour: int = 10) -> datetime:
    """Heure à laquelle le soleil passe sous cette hauteur, le soir."""
    quand = h(14, jour=jour)
    while hauteur(quand) >= seuil:
        quand += timedelta(seconds=PAS)
    return quand


def courbe(debut: datetime, fin: datetime) -> list[tuple[datetime, str]]:
    """Une mesure toutes les 5 min, divisée par deux à chaque degré perdu."""
    mesures = []
    while debut < fin:
        mesures.append((debut, str(round(min(20000, 300 * 2 ** hauteur(debut))))))
        debut += timedelta(minutes=5)
    return mesures


class Banc:
    """Une instance du blueprint et l'heure de chaque action."""

    def __init__(self, hass: HomeAssistant, freezer) -> None:
        self.hass = hass
        self.freezer = freezer
        self.faits: list[datetime] = []
        hass.services.async_register("test", "fermer", self._fermer)

    async def _fermer(self, _) -> None:
        self.faits.append(self.maintenant)

    @property
    def maintenant(self) -> datetime:
        fige = self.freezer.time_to_freeze.replace(tzinfo=ZoneInfo("UTC"))
        return fige.astimezone(FUSEAU)

    def soleil(self) -> None:
        avant, apres = (
            hauteur(self.maintenant + timedelta(minutes=m)) for m in (0, 1)
        )
        self.hass.states.async_set(
            "sun.sun", "x", {"elevation": round(avant, 2), "rising": apres > avant}
        )

    async def demarrer(self, quand: datetime, lux: str, seuil: int = 40) -> None:
        self.freezer.move_to(quand)
        self.soleil()
        self.hass.states.async_set(LUX, lux)
        cible = pathlib.Path(self.hass.config.config_dir)
        cible = cible / "blueprints/automation/lobdt/soir.yaml"
        cible.parent.mkdir(parents=True)
        shutil.copy(BLUEPRINT, cible)
        assert await async_setup_component(
            self.hass,
            "automation",
            {
                "automation": {
                    "id": "soir",
                    "alias": "soir",
                    "use_blueprint": {
                        "path": "lobdt/soir.yaml",
                        "input": {
                            "illuminance_sensor": LUX,
                            "illuminance_threshold": seuil,
                            "evening_actions": [{"action": "test.fermer"}],
                        },
                    },
                }
            },
        )
        await self.hass.async_block_till_done()
        assert self.hass.states.get(AUTOMATISATION).state == "on"

    async def jusqua(self, fin: datetime, mesures=()) -> None:
        reste = [m for m in mesures if m[0] > self.maintenant]
        tour = 0
        while self.maintenant < fin:
            self.freezer.tick(PAS)
            tour += 1
            while reste and reste[0][0] <= self.maintenant:
                self.hass.states.async_set(LUX, reste.pop(0)[1])
            if tour % 4 == 0:
                self.soleil()
            async_fire_time_changed(self.hass, self.maintenant)
            await self.hass.async_block_till_done()


@pytest.fixture
async def banc(hass: HomeAssistant, freezer, tmp_path) -> Banc:
    hass.config.config_dir = str(tmp_path)
    await hass.config.async_set_time_zone(str(FUSEAU))
    return Banc(hass, freezer)


@pytest.mark.parametrize("seuil", [40, 350])
async def test_une_fois_par_soir(banc, seuil) -> None:
    """Six minutes après le passage sous le seuil, puis plus rien."""
    mesures = courbe(h(14), h(23))
    sombre = next(quand for quand, lux in mesures if int(lux) < seuil)
    await banc.demarrer(h(14), "20000", seuil)
    await banc.jusqua(h(23), mesures)
    assert len(banc.faits) == 1
    assert timedelta(minutes=6) <= banc.faits[0] - sombre <= timedelta(minutes=7)


async def test_rien_le_matin_et_deux_soirs_de_suite(banc) -> None:
    mesures = courbe(h(0, 30), h(23, jour=11))
    await banc.demarrer(h(0, 30), "0")
    await banc.jusqua(h(23, jour=11), mesures)
    assert [quand.day for quand in banc.faits] == [10, 11]
    assert all(quand.hour >= 16 for quand in banc.faits)


async def test_orage_de_midi(banc) -> None:
    await banc.demarrer(h(11), "20000")
    await banc.jusqua(h(15), [(h(12), "10"), (h(13), "20000")])
    assert banc.faits == []


async def test_deja_sombre_avant_le_soir(banc) -> None:
    await banc.demarrer(h(13), "10")
    await banc.jusqua(h(23))
    debut = passe(5)
    assert len(banc.faits) == 1
    assert timedelta(minutes=6) <= banc.faits[0] - debut <= timedelta(minutes=9)


@pytest.mark.parametrize("decalage", range(-10, 11, 2))
async def test_une_mesure_fausse(banc, decalage) -> None:
    """Une seule mesure à zéro ne ferme rien, même au moment où le soir commence."""
    fausse = passe(5) + timedelta(minutes=decalage)
    await banc.demarrer(h(15), "20000")
    await banc.jusqua(
        fausse + timedelta(minutes=12),
        [(fausse, "0"), (fausse + timedelta(minutes=5), "2000")],
    )
    assert banc.faits == []


@pytest.mark.parametrize("etat", ["unavailable", "unknown"])
async def test_capteur_en_panne(banc, etat) -> None:
    await banc.demarrer(h(15), etat)
    await banc.jusqua(h(23))
    assert len(banc.faits) == 1
    assert -7 < hauteur(banc.faits[0]) < -6


async def test_capteur_de_retour_et_deja_sombre(banc) -> None:
    await banc.demarrer(passe(-2), "unavailable")
    retour = passe(-2) + timedelta(minutes=2)
    await banc.jusqua(passe(-5), [(retour, "30")])
    assert len(banc.faits) == 1


@pytest.mark.parametrize(
    ("quand", "lux", "derniere_fois", "attendu"),
    [
        pytest.param(passe(-4), "3", passe(-3, 9), 1, id="pas encore fait"),
        pytest.param(passe(-4), "3", None, 1, id="jamais fait"),
        pytest.param(passe(-4), "3", passe(-3), 0, id="deja fait ce soir"),
        pytest.param(passe(-7), "unavailable", passe(-3, 9), 1, id="limite passee"),
        pytest.param(passe(-10), "0", passe(-3, 9), 0, id="trop tard"),
        pytest.param(h(7), "3", passe(-3, 9), 0, id="matin"),
        pytest.param(h(14), "20000", passe(-3, 9), 0, id="jour"),
    ],
)
async def test_demarrage_de_home_assistant(
    banc, quand, lux, derniere_fois, attendu
) -> None:
    if derniere_fois:
        etat = State(
            AUTOMATISATION, "on", {"last_triggered": derniere_fois.isoformat()}
        )
        mock_restore_cache(banc.hass, [etat])
    banc.hass.set_state(CoreState.not_running)
    await banc.demarrer(quand, lux)
    await banc.hass.async_start()
    await banc.hass.async_block_till_done()
    assert len(banc.faits) == attendu
