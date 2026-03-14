import { MAP_ASSET_PATHS } from "./scaffold-data.js";

export const LEGACY_ASSET_SOURCES = {
  atlas: "/assets/legacy/art/capture-alpha.png",
  banner: "/assets/legacy/ui/title-banner.png",
  title: "/assets/legacy/ui/title.png",
};

export function createShellAssetState() {
  return {
    atlas: createAssetEntry("atlas", LEGACY_ASSET_SOURCES.atlas),
    banner: createAssetEntry("banner", LEGACY_ASSET_SOURCES.banner),
    title: createAssetEntry("title", LEGACY_ASSET_SOURCES.title),
  };
}

function createAssetEntry(id, src) {
  return {
    error: null,
    height: 0,
    id,
    src,
    status: "pending",
    width: 0,
  };
}

export function registerImageAsset(entry, element, onUpdate) {
  if (!element) {
    entry.status = "error";
    entry.error = "missing-image-element";
    onUpdate();
    return;
  }

  const markLoaded = () => {
    entry.status = "loaded";
    entry.error = null;
    entry.width = element.naturalWidth;
    entry.height = element.naturalHeight;
    onUpdate();
  };

  const markError = () => {
    entry.status = "error";
    entry.error = `failed-to-load:${entry.src}`;
    onUpdate();
  };

  element.addEventListener("load", markLoaded, { once: true });
  element.addEventListener("error", markError, { once: true });
  element.src = entry.src;

  if (element.complete && element.naturalWidth > 0) {
    markLoaded();
  }
}

export function buildMapManifest() {
  return MAP_ASSET_PATHS.map((item) => ({
    ...item,
    imported: true,
  }));
}
