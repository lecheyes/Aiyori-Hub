"""Rotas HTTP `/api/plugins*` para o gerenciador unificado de Plugins (Animes e Cinema)."""
from __future__ import annotations

from fastapi import Body, FastAPI, HTTPException, Request

from .plugins import PluginError, PluginManager


def register(app: FastAPI, *, manager: PluginManager, require_loopback) -> None:
    """Registra rotas declarativas de plugins (mutações exigem loopback / LAN_LOCAL_ONLY)."""

    @app.get("/api/plugins")
    async def plugins_list(scope: str = "all"):
        return manager.list_installed(scope=scope)

    @app.get("/api/plugins/catalog")
    async def plugins_catalog(scope: str = "all"):
        return manager.catalog(scope=scope)

    @app.post("/api/plugins/install")
    async def plugins_install(request: Request, body: dict = Body(default={})):
        require_loopback(request)
        if not isinstance(body, dict):
            raise HTTPException(400, "corpo inválido")
        try:
            plugin, created = await manager.install(
                catalog_id=str(body.get("catalog_id") or "").strip(),
                manifest_url=str(body.get("manifest_url") or "").strip(),
                manifest=body.get("manifest") if isinstance(body.get("manifest"), dict) else None,
                scope=str(body.get("scope") or "").strip() or None,
                apikey=str(body.get("apikey") or "").strip(),
                headers=body.get("headers") if isinstance(body.get("headers"), dict) else None,
            )
        except KeyError:
            raise HTTPException(404, "item do catálogo não encontrado") from None
        except (PluginError, ValueError) as e:
            raise HTTPException(400, str(e)) from e
        return {"plugin": plugin, "created": created}

    @app.get("/api/plugins/registries")
    async def plugins_registries():
        return {"registries": manager.list_registries()}

    @app.post("/api/plugins/registries")
    async def plugins_registries_add(request: Request, body: dict = Body(default={})):
        require_loopback(request)
        if not isinstance(body, dict):
            raise HTTPException(400, "corpo inválido")
        try:
            reg = await manager.add_registry(
                url=str(body.get("url") or "").strip(),
                name=str(body.get("name") or "").strip(),
            )
        except (PluginError, ValueError) as e:
            raise HTTPException(400, str(e)) from e
        return {"registry": reg, "registries": manager.list_registries()}

    @app.post("/api/plugins/registries/refresh")
    async def plugins_registries_refresh(request: Request, body: dict = Body(default={})):
        require_loopback(request)
        url = str((body or {}).get("url") or "").strip() if isinstance(body, dict) else ""
        try:
            return await manager.refresh_registries(url=url)
        except KeyError:
            raise HTTPException(404, "registro não encontrado") from None
        except (PluginError, ValueError) as e:
            raise HTTPException(400, str(e)) from e

    @app.delete("/api/plugins/registries")
    async def plugins_registries_delete(request: Request, url: str = ""):
        require_loopback(request)
        target = str(url or "").strip()
        if not target:
            try:
                raw = await request.json()
                if isinstance(raw, dict):
                    target = str(raw.get("url") or "").strip()
            except ValueError:
                target = ""
        if not target:
            raise HTTPException(400, "informe a URL do registro")
        if not manager.delete_registry(target):
            raise HTTPException(404, "registro não encontrado")
        return {"ok": True, "registries": manager.list_registries()}

    @app.post("/api/plugins/{plugin_id}/toggle")
    async def plugins_toggle(request: Request, plugin_id: str, body: dict = Body(default={})):
        require_loopback(request)
        enabled = body.get("enabled") if isinstance(body, dict) and "enabled" in body else None
        try:
            plugin = manager.toggle(plugin_id, enabled=bool(enabled) if enabled is not None else None)
        except KeyError:
            raise HTTPException(404, "plugin não encontrado") from None
        return {"plugin": plugin}

    @app.post("/api/plugins/{plugin_id}/update")
    async def plugins_update(request: Request, plugin_id: str):
        require_loopback(request)
        try:
            return await manager.update(plugin_id)
        except KeyError:
            raise HTTPException(404, "plugin não encontrado") from None
        except (PluginError, ValueError) as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/plugins/{plugin_id}/health")
    async def plugins_health(request: Request, plugin_id: str):
        require_loopback(request)
        try:
            return await manager.health(plugin_id)
        except KeyError:
            raise HTTPException(404, "plugin não encontrado") from None

    @app.delete("/api/plugins/{plugin_id}")
    async def plugins_delete(request: Request, plugin_id: str):
        require_loopback(request)
        if not manager.delete(plugin_id):
            raise HTTPException(404, "plugin não encontrado")
        return {"ok": True}
