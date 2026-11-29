"""Update entities — make tracked repos show up in Settings → Updates."""
from __future__ import annotations

from typing import Any

from awesomeversion import AwesomeVersionException
from homeassistant.components.update import (
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, REF_TYPE_BRANCH, REF_TYPE_COMMIT, REF_TYPE_RELEASE
from .coordinator import PrivateHacsCoordinator
from .manager import PrivateHacsManager
from .repository import Repository


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: PrivateHacsCoordinator = data["coordinator"]
    manager: PrivateHacsManager = data["manager"]
    known: dict[str, PrivateHacsUpdateEntity] = {}

    @callback
    def _sync_entities() -> None:
        current = {repo.key: repo for repo in manager.store.all()}

        new = [
            PrivateHacsUpdateEntity(coordinator, manager, entry, repo)
            for key, repo in current.items()
            if key not in known
        ]
        for entity in new:
            known[entity.repo_key] = entity
        if new:
            async_add_entities(new)

        ent_reg = er.async_get(hass)
        for key in [k for k in known if k not in current]:
            entity = known.pop(key)
            if entity.entity_id and ent_reg.async_get(entity.entity_id):
                ent_reg.async_remove(entity.entity_id)

    _sync_entities()
    entry.async_on_unload(coordinator.async_add_listener(_sync_entities))


class PrivateHacsUpdateEntity(
    CoordinatorEntity[PrivateHacsCoordinator], UpdateEntity
):
    """One tracked GitHub repository."""

    _attr_has_entity_name = False
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL | UpdateEntityFeature.RELEASE_NOTES
    )

    def __init__(
        self,
        coordinator: PrivateHacsCoordinator,
        manager: PrivateHacsManager,
        entry: ConfigEntry,
        repo: Repository,
    ) -> None:
        super().__init__(coordinator)
        self._manager = manager
        self.repo_key = repo.key
        self._full_name = repo.full_name
        self._attr_unique_id = f"{entry.entry_id}_{repo.key}"
        self._attr_name = repo.full_name

    @property
    def _repo(self) -> Repository | None:
        return self._manager.store.get(self._full_name)

    @property
    def available(self) -> bool:
        return super().available and self._repo is not None

    @property
    def title(self) -> str | None:
        repo = self._repo
        return (repo.integration_name if repo else None) or self._full_name

    @property
    def entity_picture(self) -> str | None:
        repo = self._repo
        if repo and repo.integration_name:
            return (
                "https://brands.home-assistant.io/_/"
                f"{repo.integration_name}/icon.png"
            )
        return None

    @property
    def installed_version(self) -> str | None:
        repo = self._repo
        if not repo:
            return None
        if repo.ref_type in (REF_TYPE_BRANCH, REF_TYPE_COMMIT):
            return repo.installed_sha[:7] if repo.installed_sha else None
        return repo.installed_version

    @property
    def latest_version(self) -> str | None:
        info = (self.coordinator.data or {}).get(self.repo_key)
        if info and info.version:
            return info.version
        # Unknown latest → report "up to date" rather than a bogus update.
        return self.installed_version

    @property
    def release_url(self) -> str | None:
        info = (self.coordinator.data or {}).get(self.repo_key)
        return (info.release_url if info else None) or (
            f"https://github.com/{self._full_name}"
        )

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        repo = self._repo
        if repo and repo.ref_type == REF_TYPE_RELEASE:
            try:
                return super().version_is_newer(latest_version, installed_version)
            except AwesomeVersionException:
                pass  # non-semver tags: fall back to a plain comparison
        return latest_version != installed_version

    async def async_release_notes(self) -> str | None:
        info = (self.coordinator.data or {}).get(self.repo_key)
        if info and info.release_notes:
            return info.release_notes
        repo = self._repo
        if repo and repo.ref_type == REF_TYPE_BRANCH:
            return (
                f"New commits on branch `{repo.ref}`: "
                f"`{self.installed_version or '?'}` → `{self.latest_version}`.\n\n"
                f"[Compare on GitHub]({self.release_url})"
            )
        return None

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        try:
            await self._manager.install_or_update(self._full_name)
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(str(err)) from err
