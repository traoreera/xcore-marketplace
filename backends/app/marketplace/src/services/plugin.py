from __future__ import annotations

import re
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models.plugin import Category, Plugin, PluginVersion, plugin_category_table


def _slugify(name: str) -> str:
    slug = name.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug)
    return re.sub(r"-+", "-", slug)


class PluginService:
    def __init__(self, session: AsyncSession):
        self._s = session

    async def create(
        self,
        developer_id: str,
        name: str,
        description: Optional[str] = None,
        homepage: Optional[str] = None,
        repository: Optional[str] = None,
        category_ids: Optional[List[str]] = None,
        visibility: str = "public",
        tenant_id: Optional[str] = None,
    ) -> Plugin:
        if visibility not in ("public", "private"):
            raise ValueError(f"visibility invalide : '{visibility}' (attendu : public ou private)")
        slug = _slugify(name)
        existing = await self._s.scalar(select(Plugin).where(Plugin.slug == slug))
        if existing:
            raise ValueError(f"Un plugin avec le slug '{slug}' existe déjà.")
        plugin = Plugin(
            developer_id=developer_id,
            name=name,
            slug=slug,
            description=description,
            homepage=homepage,
            repository=repository,
            visibility=visibility,
            tenant_id=tenant_id,
        )
        self._s.add(plugin)
        await self._s.flush()

        if category_ids:
            from ..models.plugin import plugin_category_table
            from sqlalchemy import insert as _insert
            result = await self._s.execute(
                select(Category.id).where(Category.id.in_(category_ids))
            )
            valid_ids = [row[0] for row in result.all()]
            if valid_ids:
                await self._s.execute(
                    _insert(plugin_category_table).values([
                        {"plugin_id": plugin.id, "category_id": cid}
                        for cid in valid_ids
                    ])
                )
            await self._s.flush()

        return plugin

    async def get(self, plugin_id: str) -> Optional[Plugin]:
        return await self._s.scalar(
            select(Plugin)
            .where(Plugin.id == plugin_id)
            .options(selectinload(Plugin.versions), selectinload(Plugin.categories))
        )

    async def get_by_slug(self, slug: str) -> Optional[Plugin]:
        return await self._s.scalar(
            select(Plugin)
            .where(Plugin.slug == slug)
            .options(selectinload(Plugin.versions), selectinload(Plugin.categories))
        )

    @staticmethod
    def _visibility_clause(viewer_id: Optional[str], viewer_tenant_ids: Optional[set]):
        """(public) OU (privé ET (propriétaire OU membre de l'équipe propriétaire)).

        `viewer_tenant_ids` est aujourd'hui peuplé avec au plus l'équipe
        active du viewer (claim `tenant_id` du JWT) — pas "toutes les équipes
        dont il a jamais été membre" (ce que faisait xorgs avec un set
        multi-org). Reste un set pour pouvoir élargir plus tard sans
        retoucher cette clause, si on ajoute une vraie liste d'appartenances."""
        clause = Plugin.visibility == "public"
        if viewer_id:
            clause = clause | (Plugin.developer_id == viewer_id)
        if viewer_tenant_ids:
            clause = clause | (Plugin.tenant_id.in_(viewer_tenant_ids))
        return clause

    async def count_published(
        self,
        search: Optional[str] = None,
        category_id: Optional[str] = None,
        viewer_id: Optional[str] = None,
        viewer_tenant_ids: Optional[set] = None,
    ) -> int:
        from sqlalchemy import func

        q = (
            select(func.count())
            .select_from(Plugin)
            .where(Plugin.is_published == True)  # noqa: E712
            .where(self._visibility_clause(viewer_id, viewer_tenant_ids))
        )
        if search:
            q = q.where(
                Plugin.name.ilike(f"%{search}%")
                | Plugin.description.ilike(f"%{search}%")
            )
        if category_id:
            q = q.where(
                Plugin.id.in_(
                    select(plugin_category_table.c.plugin_id).where(
                        plugin_category_table.c.category_id == category_id
                    )
                )
            )
        return (await self._s.scalar(q)) or 0

    async def list_published(
        self,
        limit: int = 50,
        offset: int = 0,
        search: Optional[str] = None,
        category_id: Optional[str] = None,
        sort: Optional[str] = "newest",
        viewer_id: Optional[str] = None,
        viewer_tenant_ids: Optional[set] = None,
    ) -> List[Plugin]:
        _sort_col = {
            "downloads": Plugin.download_count.desc(),
            "rating": Plugin.avg_rating.desc(),
            "security": Plugin.avg_rating.desc(),  # fallback: no dedicated security col
        }.get(sort or "newest", Plugin.updated_at.desc())
        q = (
            select(Plugin)
            .where(Plugin.is_published == True)  # noqa: E712
            .where(self._visibility_clause(viewer_id, viewer_tenant_ids))
            .options(selectinload(Plugin.versions), selectinload(Plugin.categories))
            .order_by(_sort_col)
            .limit(limit)
            .offset(offset)
        )
        if search:
            q = q.where(
                Plugin.name.ilike(f"%{search}%")
                | Plugin.description.ilike(f"%{search}%")
            )
        if category_id:
            q = q.where(
                Plugin.id.in_(
                    select(plugin_category_table.c.plugin_id).where(
                        plugin_category_table.c.category_id == category_id
                    )
                )
            )
        return list((await self._s.execute(q)).scalars().all())

    async def can_view(
        self,
        plugin: Plugin,
        viewer_id: Optional[str],
        viewer_tenant_ids: Optional[set] = None,
    ) -> bool:
        if plugin.visibility != "private":
            return True
        if viewer_id and viewer_id == plugin.developer_id:
            return True
        if plugin.tenant_id and viewer_tenant_ids and plugin.tenant_id in viewer_tenant_ids:
            return True
        return False

    async def list_by_developer(self, developer_id: str) -> List[Plugin]:
        result = await self._s.execute(
            select(Plugin)
            .where(Plugin.developer_id == developer_id)
            .options(selectinload(Plugin.versions), selectinload(Plugin.categories))
            .order_by(Plugin.updated_at.desc())
        )
        return list(result.scalars().all())

    # Aligné sur SCORE_AUTO_APPROVE du pipeline (pipelines/models.py)
    SCORE_AUTO_PUBLISH = 20

    async def add_version(
        self,
        plugin: Plugin,
        version: str,
        anomaly_score: int = 0,
        merkle_root: Optional[str] = None,
        is_stable: bool = False,
        changelog: Optional[str] = None,
    ) -> PluginVersion:
        from pipelines.models import SCORE_AUTO_REJECT

        # Un tag Git est immuable : re-soumettre le même (plugin_id, version)
        # avec un merkle_root IDENTIQUE — CI recompute rejoué, webhook retry,
        # dev qui relance le workflow — est un no-op légitime, pas une erreur.
        # Sans ce check, l'INSERT plus bas viole la contrainte
        # UNIQUE(plugin_id, version) avec une IntegrityError non rattrapée
        # par l'appelant (tasks.py), laissant la Submission bloquée à
        # "processing" indéfiniment (voir tasks.py::_run_pipeline).
        #
        # Mais un merkle_root DIFFÉRENT sous le même numéro de version est un
        # vrai conflit — le code a changé sans que le développeur incrémente
        # la version (plugin.yaml oublié, tag retaggé sur un autre commit).
        # Republier silencieusement l'ancienne version comme si de rien
        # n'était cacherait ce problème ; on refuse explicitement à la place.
        existing = await self._s.scalar(
            select(PluginVersion)
            .where(PluginVersion.plugin_id == plugin.id)
            .where(PluginVersion.version == version)
        )
        if existing is not None:
            if existing.merkle_root == merkle_root:
                return existing
            raise ValueError(
                f"La version {version} de « {plugin.name} » est déjà publiée avec un "
                "contenu différent (merkle root différent). Incrémentez le numéro de "
                "version dans plugin.yaml pour publier ces changements."
            )

        if anomaly_score >= SCORE_AUTO_REJECT:
            publish_status = "rejected"
        # `<` comme determine_status() : un score de 20 donne "manual_review"
        # au niveau de la soumission, il ne doit pas être auto-publié ici.
        elif anomaly_score < self.SCORE_AUTO_PUBLISH:
            publish_status = "auto_published"
        else:
            publish_status = "manual_review"

        pv = PluginVersion(
            plugin_id=plugin.id,
            version=version,
            anomaly_score=anomaly_score,
            merkle_root=merkle_root,
            is_stable=is_stable,
            changelog=changelog,
            publish_status=publish_status,
        )
        self._s.add(pv)

        # Une version en revue manuelle n'est PAS publiée : elle le sera quand un
        # admin l'approuvera. On ne touche pas à is_published dans ce cas, pour
        # ne pas dépublier les versions déjà approuvées du même plugin.
        if publish_status == "auto_published":
            plugin.is_published = True
        elif publish_status == "rejected":
            plugin.is_published = False

        await self._s.flush()
        return pv

    async def yank_version(
        self,
        plugin_id: str,
        version: str,
        reason: Optional[str] = None,
    ) -> Optional[PluginVersion]:
        """Retire une version spécifique sans la supprimer."""
        result = await self._s.execute(
            select(PluginVersion)
            .where(PluginVersion.plugin_id == plugin_id)
            .where(PluginVersion.version == version)
        )
        pv = result.scalar_one_or_none()
        if pv is None:
            return None
        pv.is_yanked = True
        pv.yanked_reason = reason
        pv.publish_status = "yanked"
        await self._s.flush()
        return pv
