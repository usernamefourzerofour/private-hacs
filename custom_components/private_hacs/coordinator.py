"""Polls GitHub for the latest available version of every tracked repo."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    DOMAIN,
    REF_TYPE_BRANCH,
    REF_TYPE_RELEASE,
    UPDATE_INTERVAL,
)
from .github import GitHubAuthError, GitHubClient, GitHubError
from .repository import Repository
from .store import RepositoryStore

_LOGGER = logging.getLogger(__name__)


@dataclass
class LatestInfo:
    """What GitHub currently offers for a tracked repository."""

    version: str | None = None
    sha: str | None = None
    release_url: str | None = None
    release_notes: str | None = None


class PrivateHacsCoordinator(DataUpdateCoordinator[dict[str, LatestInfo]]):
    """One coordinator for all tracked repositories."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: GitHubClient,
        store: RepositoryStore,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.client = client
        self.store = store

    async def _async_update_data(self) -> dict[str, LatestInfo]:
        repos = self.store.all()
        previous = self.data or {}
        results = await asyncio.gather(
            *(self._fetch(repo) for repo in repos), return_exceptions=True
        )

        data: dict[str, LatestInfo] = {}
        errors = 0
        for repo, result in zip(repos, results):
            if isinstance(result, GitHubAuthError):
                raise ConfigEntryAuthFailed("GitHub token rejected") from result
            if isinstance(result, BaseException):
                errors += 1
                _LOGGER.debug(
                    "Update check failed for %s: %s", repo.full_name, result
                )
                if repo.key in previous:
                    data[repo.key] = previous[repo.key]
                continue
            data[repo.key] = result

        if repos and errors == len(repos):
            raise UpdateFailed("Could not check any repository for updates")
        return data

    async def _fetch(self, repo: Repository) -> LatestInfo:
        if repo.ref_type == REF_TYPE_RELEASE:
            release = await self.client.get_latest_release(repo.full_name)
            if not release:
                return LatestInfo()
            return LatestInfo(
                version=release.get("tag_name"),
                release_url=release.get("html_url"),
                release_notes=release.get("body") or None,
            )

        if repo.ref_type == REF_TYPE_BRANCH and repo.ref:
            sha = await self.client.get_branch_commit(repo.full_name, repo.ref)
            if not sha:
                raise GitHubError(f"Branch {repo.ref!r} not found")
            url = f"https://github.com/{repo.full_name}/commits/{repo.ref}"
            if repo.installed_sha and repo.installed_sha != sha:
                url = (
                    f"https://github.com/{repo.full_name}/compare/"
                    f"{repo.installed_sha[:12]}...{sha[:12]}"
                )
            return LatestInfo(version=sha[:7], sha=sha, release_url=url)

        # Pinned tag / commit: nothing newer can appear on its own.
        return LatestInfo(
            version=repo.installed_version or repo.ref,
            sha=repo.installed_sha,
        )
