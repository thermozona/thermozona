"""Load Thermozona Pro when it is installed next to this integration."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import IntegrationNotFound, async_get_integration

from . import (
    CONF_HOT_WATER,
    CONF_PRICE_CHARGING,
    CONF_PRICE_MODE,
    CONF_PRO,
    CONF_SCHEDULE_RECOVERY,
    CONF_THERMAL_COMPENSATION,
    CONF_ZONES,
    DOMAIN,
)
from .planning import PLANNING_API_VERSION, Planning

_LOGGER = logging.getLogger(__name__)

PRO_DOMAIN = "thermozona_pro"
PRO_URL = "https://thermozona.com"
ISSUES = ("pro_not_installed", "pro_incompatible", "pro_failed")


def configured_planning_features(config: dict[str, Any]) -> list[str]:
    """Return the configured options that do nothing without Thermozona Pro."""
    features = []
    zones = config.get(CONF_ZONES, {}).values()
    if config.get(CONF_PRICE_CHARGING, {}).get(CONF_PRICE_MODE, "off") != "off" or any(
        zone.get(CONF_PRICE_CHARGING) for zone in zones
    ):
        features.append(CONF_PRICE_CHARGING)
    hot_water = config.get(CONF_HOT_WATER, {})
    if hot_water.get("mode") == "auto" or "smart_charging" in hot_water:
        features.append(CONF_HOT_WATER)
    if any(zone.get(CONF_SCHEDULE_RECOVERY, {}).get("enabled") for zone in zones):
        features.append(CONF_SCHEDULE_RECOVERY)
    if config.get(CONF_THERMAL_COMPENSATION, {}).get("enabled"):
        features.append(CONF_THERMAL_COMPENSATION)
    return features


async def async_load_planning(hass: HomeAssistant, config: dict[str, Any]) -> Planning:
    """Return the Pro planners, or the basic ones when Pro cannot be used.

    A missing or broken Pro package must never stop room heating.
    """
    planning = Planning()
    issue = None
    try:
        integration = await async_get_integration(hass, PRO_DOMAIN)
        component = await integration.async_get_component()
        if component.PLANNING_API_VERSION != PLANNING_API_VERSION:
            issue = "pro_incompatible"
        else:
            planning = await component.async_create_planning(hass, config)
    except IntegrationNotFound:
        if CONF_PRO in config or configured_planning_features(config):
            issue = "pro_not_installed"
    except Exception:
        issue = "pro_failed"
        _LOGGER.exception("Thermozona Pro could not be loaded; continuing without it")

    for issue_id in ISSUES:
        if issue_id != issue:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    if issue is not None:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=issue,
            translation_placeholders={
                "features": ", ".join(configured_planning_features(config)) or CONF_PRO,
            },
            learn_more_url=PRO_URL,
        )
    return planning
