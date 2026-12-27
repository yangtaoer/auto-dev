//! Native theme catalogue. Only the two small contact sheets are compiled
//! into the installer. Per-theme animation and paper use a verified local cache.
use crate::{
    Desk, Skin, Studio,
    api::{Api, ORIGIN},
    color,
    view::*,
};
use rsa::sha2::{Digest, Sha256};
use serde_json::{Value as V, json};
use slint::{ComponentHandle, Image};
use std::{
    path::{Path, PathBuf},
    sync::LazyLock,
    time::Duration,
};

const CDN: &str = "https://auto-dev-oss.oss-cn-chengdu.aliyuncs.com";
static SYSTEM: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../app/static/themes/catalog.json"))
        .expect("system themes")
});
static CONTENT: LazyLock<V> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../app/static/desktop-scenes/catalog.json"))
        .expect("desktop assets")
});
pub fn builtin(key: &str) -> V {
    let items = arr(&SYSTEM, "themes");
    items
        .iter()
        .find(|t| t["id"] == key)
        .unwrap_or(&items[0])
        .clone()
}
pub fn number(item: &V) -> i32 {
    let key = first(item, &["base_theme_id", "id"]);
    arr(&SYSTEM, "themes")
        .iter()
        .position(|v| v["id"] == key)
        .unwrap_or_default() as i32
}
fn size(value: &V, fallback: f32) -> f32 {
    text(value)
        .trim_end_matches("px")
        .parse::<f32>()
        .ok()
        .filter(|v| v.is_finite() && *v >= 0.)
        .map(|v| v.min(24.))
        .unwrap_or(fallback)
}
fn contrast(col: slint::Color) -> slint::Color {
    let l = [col.red(), col.green(), col.blue()]
        .iter()
        .zip([0.2126, 0.7152, 0.0722])
        .map(|(n, w)| {
            let c = *n as f32 / 255.;
            w * if c <= 0.04045 {
                c / 12.92
            } else {
                ((c + 0.055) / 1.055).powf(2.4)
            }
        })
        .sum::<f32>();
    color(if l > 0.179 { "#111718" } else { "#ffffff" })
}
fn kit(t: &V, settings: &V) -> Skin {
    let pos = number(t);
    let tokens = &t["tokens"];
    let theme = builtin(&s(&arr(&SYSTEM, "themes")[pos as usize], "id"));
    let read = |key: &str| {
        let val = tokens[key]
            .as_str()
            .filter(|v| v.starts_with('#') && v.len() == 7);
        color(
            val.or_else(|| theme["tokens"][key].as_str())
                .unwrap_or("#133e36"),
        )
    };
    let opt = |key: &str, alt: &str| {
        if tokens[key].is_string() {
            read(key)
        } else {
            read(alt)
        }
    };
    let comp = &t["components"];
    let primary = opt("skin-primary-bg", "skin-accent");
    // Edge construction, type, control silhouette, depth and ornament vary
    // independently. Workshop component tokens override the base collection.
    let (card, button, field, depth, western) = match pos {
        1 => (21., 18., 14., 2, "Segoe UI"),
        2 => (23., 19., 18., 1, "Segoe UI"),
        3 => (7., 5., 5., 1, "Georgia"),
        4 => (4., 3., 3., 3, "Georgia"),
        5 => (18., 16., 13., 2, "Segoe UI"),
        6 => (5., 3., 3., 0, "Bahnschrift"),
        7 => (16., 10., 9., 1, "Georgia"),
        8 => (0., 0., 0., 3, "Consolas"),
        9 => (1., 1., 1., 0, "Bahnschrift"),
        _ => (16., 11., 10., 1, "Bahnschrift"),
    };
    let font = match s(comp, "font").as_str() {
        "serif" => "SimSun",
        "mono" => "Consolas",
        "sans" => "Microsoft YaHei UI",
        _ => match pos {
            3 | 4 | 7 => "SimSun",
            8 => "Consolas",
            _ => "Microsoft YaHei UI",
        },
    };
    let depth = match s(comp, "surface").as_str() {
        "flat" => 0,
        "soft" => 1,
        "raised" => 2,
        _ => depth,
    };
    Skin {
        id: s(t, "id").into(),
        name: s(t, "name").into(),
        scene: pos,
        night: t["mode"] == "dark",
        bg: read("skin-bg"),
        paper: opt("skin-card-bg", "skin-surface"),
        soft: read("skin-surface-alt"),
        rail: read("skin-sidebar"),
        ink: read("skin-ink"),
        muted: read("skin-muted"),
        success: read("skin-success"),
        success_soft: read("skin-success-soft"),
        danger: read("skin-danger"),
        danger_soft: read("skin-danger-soft"),
        warning: read("skin-warning"),
        warning_soft: read("skin-warning-soft"),
        info: read("skin-info"),
        info_soft: read("skin-info-soft"),
        line: read("skin-line"),
        accent: read("skin-accent"),
        hover: read("skin-hover"),
        button: opt("skin-button-bg", "skin-surface"),
        button_ink: opt("skin-button-ink", "skin-ink"),
        field: opt("skin-field-bg", "skin-surface"),
        field_ink: opt("skin-field-ink", "skin-ink"),
        primary,
        primary_ink: if tokens["skin-primary-ink"].is_string() {
            read("skin-primary-ink")
        } else {
            contrast(primary)
        },
        nav: opt("skin-nav-ink", "skin-ink"),
        selected: opt("skin-nav-active-bg", "skin-surface"),
        nav_ink: opt("skin-nav-active-ink", "skin-ink"),
        card_radius: size(&tokens["skin-card-radius"], card),
        button_radius: size(&tokens["skin-button-radius"], button),
        field_radius: size(&tokens["skin-field-radius"], field),
        depth,
        display: font.into(),
        numbers: western.into(),
        spacious: settings["density"] == "comfortable",
        large: settings["font_size"] == "large",
    }
}
#[derive(Default, Clone)]
pub struct Art {
    pub atlas: Option<Image>,
    pub paper: Option<Image>,
}
#[derive(Default)]
pub struct Theme {
    pub applied: V,
    pub sample: Option<V>,
    pub settings: V,
    pub art: Art,
    pub sample_art: Art,
    pub serial: u64,
    pub loading: bool,
}
impl Theme {
    pub fn paint(&self, ui: &Desk) {
        let style = ui.global::<Studio>();
        let t = self.sample.as_ref().unwrap_or(&self.applied);
        let t = if t.is_object() {
            t.clone()
        } else {
            builtin("")
        };
        style.set_kit(kit(&t, &self.settings));
        style.set_previewing(self.sample.is_some());
        style.set_trial(yes(&t, "trial"));
        style.set_fetching(self.loading);
        let art = if self.sample.is_some() {
            &self.sample_art
        } else {
            &self.art
        };
        style.set_atlas(art.atlas.clone().unwrap_or_default());
        style.set_has_atlas(art.atlas.is_some());
        style.set_backdrop(art.paper.clone().unwrap_or_default());
        style.set_has_paper(art.paper.is_some());
    }
    pub fn values(&self, t: &V) -> V {
        let get =
            |key: &str, default: &str| self.settings[key].as_str().unwrap_or(default).to_string();
        json!({"theme_id":t["id"],"motion":get("motion","full"),"density":get("density","compact"),"font_size":get("font_size","normal")})
    }
    pub fn limited(&self) -> bool {
        matches!(self.settings["motion"].as_str(), Some("static" | "reduced"))
    }
}
pub struct Resources {
    pub theme: V,
    pub animation: Vec<u8>,
    pub paper: Vec<u8>,
}
impl Resources {
    pub fn images(&self) -> Art {
        Art {
            atlas: decode(&self.animation, true),
            paper: decode(&self.paper, false),
        }
    }
}
pub fn decode(data: &[u8], atlas: bool) -> Option<Image> {
    let reader = image::ImageReader::new(std::io::Cursor::new(data))
        .with_guessed_format()
        .ok()?;
    let (w, h) = reader.into_dimensions().ok()?;
    if atlas && (w, h) != (2112, 1440) || u64::from(w) * u64::from(h) > 15_000_000 {
        return None;
    }
    Image::load_from_data(data, None).ok()
}
fn valid(data: &[u8], spec: &V) -> bool {
    if data.is_empty() || data.len() > 12 * 1024 * 1024 {
        return false;
    }
    let sha = format!("{:x}", Sha256::digest(data));
    (spec["bytes"] == data.len() && spec["sha256"] == sha)
        || (spec["source_bytes"] == data.len() && spec["source_sha256"] == sha)
}
async fn media(client: &reqwest::Client, root: &Path, spec: &V, online: bool) -> Vec<u8> {
    let key = s(spec, "sha256");
    if key.len() != 64 || !key.bytes().all(|v| v.is_ascii_hexdigit()) {
        return vec![];
    }
    let file = root.join(&key);
    if let Ok(data) = tokio::fs::read(&file).await
        && valid(&data, spec)
    {
        return data;
    }
    if !online {
        return vec![];
    }
    // No cookies, credentials or user-supplied paths on these immutable URLs.
    let primary = format!("{CDN}/{}", s(spec, "key"));
    let backup = format!("{ORIGIN}{}", s(spec, "origin"));
    for url in [primary, backup] {
        let Ok(mut response) = client.get(url).send().await else {
            continue;
        };
        if !response.status().is_success() {
            continue;
        }
        let mut data = Vec::new();
        while let Ok(Some(chunk)) = response.chunk().await {
            if data.len() + chunk.len() > 12 * 1024 * 1024 {
                break;
            }
            data.extend_from_slice(&chunk);
        }
        if !valid(&data, spec) {
            continue;
        }
        if tokio::fs::create_dir_all(root).await.is_ok() {
            let tmp = root.join(format!(".{}.tmp", new_id()));
            if tokio::fs::write(&tmp, &data).await.is_ok() {
                let _ = tokio::fs::rename(&tmp, &file).await;
            }
            let _ = tokio::fs::remove_file(&tmp).await;
        }
        return data;
    }
    Vec::new()
}
pub async fn fetch(
    api: Api,
    cache: PathBuf,
    key: String,
    mut theme: V,
    sample: bool,
    online: bool,
) -> Resources {
    if !theme.is_object()
        && key.starts_with("workshop-")
        && online
        && let Ok(catalog) = api.get("/api/ui/themes").await
    {
        theme = arr(&catalog, "themes")
            .iter()
            .find(|t| t["id"] == key)
            .cloned()
            .unwrap_or_default();
    }
    if !theme.is_object() {
        theme = builtin(&key);
    }
    let base = first(&theme, &["base_theme_id", "id"]);
    let spec = &CONTENT[base];
    let custom = yes(&theme, "is_custom");
    let mut animation = vec![];
    let mut paper = vec![];
    if let Ok(client) = reqwest::Client::builder()
        .timeout(Duration::from_secs(18))
        .redirect(reqwest::redirect::Policy::none())
        .build()
    {
        let contact = online && !sample && !cfg!(feature = "local-fixture");
        animation = media(&client, &cache, &spec["animation"], contact).await;
        if !custom {
            paper = media(&client, &cache, &spec["background"], contact).await;
        }
    }
    if custom && online {
        // Never persist private or trial artwork to the shared public cache.
        paper = api
            .preview(&s(&theme, "background"))
            .await
            .unwrap_or_default();
        if paper.is_empty() {
            paper = api
                .preview(&s(&theme, "background_fallback"))
                .await
                .unwrap_or_default();
        }
    }
    Resources {
        theme,
        animation,
        paper,
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    #[ignore = "requires the public desktop scene mirror"]
    fn cold_preview_fetches_nothing_apply_fills_cache_and_offline_reuses_it() {
        let cache = tempfile::tempdir().unwrap();
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        rt.block_on(async {
            let api = Api::new();
            for item in arr(&SYSTEM, "themes") {
                let key = s(item, "id");
                let sample = fetch(
                    api.clone(),
                    cache.path().into(),
                    key.clone(),
                    item.clone(),
                    true,
                    true,
                )
                .await;
                assert!(sample.animation.is_empty() && sample.paper.is_empty());
                let loaded = fetch(
                    api.clone(),
                    cache.path().into(),
                    key.clone(),
                    item.clone(),
                    false,
                    true,
                )
                .await;
                let spec = &CONTENT[&key];
                assert!(valid(&loaded.animation, &spec["animation"]), "{}", key);
                assert!(valid(&loaded.paper, &spec["background"]), "{}", key);
                let image = image::load_from_memory(&loaded.animation).unwrap();
                assert_eq!((image.width(), image.height()), (2112, 1440));
                let read = fetch(
                    api.clone(),
                    cache.path().into(),
                    key,
                    item.clone(),
                    false,
                    false,
                )
                .await;
                assert_eq!(loaded.animation, read.animation);
                assert_eq!(loaded.paper, read.paper);
            }
            let file = cache
                .path()
                .join(s(&CONTENT["mint-garden"]["animation"], "sha256"));
            std::fs::write(file, b"not an image").unwrap();
            let bad = fetch(
                api,
                cache.path().into(),
                "mint-garden".into(),
                V::Null,
                false,
                false,
            )
            .await;
            assert!(bad.animation.is_empty());
        });
    }

    #[test]
    fn every_shipped_theme_has_matching_geometry_and_assets() {
        let list = arr(&SYSTEM, "themes");
        let mut ids = HashSet::new();
        for (index, item) in list.iter().enumerate() {
            let kit = kit(item, &V::Null);
            assert_eq!(kit.scene, index as i32);
            assert!(ids.insert(kit.id.to_string()));
            assert_ne!(kit.ink, kit.paper);
            assert_ne!(kit.field_ink, kit.field);
            assert!(CONTENT[kit.id.as_str()]["animation"]["bytes"].is_number());
        }
        assert_eq!(ids.len(), 10);
    }
    #[test]
    fn range_check_must_reject_unverified_media() {
        let spec = &CONTENT["mint-garden"]["animation"];
        assert!(!valid(b"untrusted", spec));
        let file = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../app/static/desktop-scenes/mint-garden.webp");
        assert!(valid(&std::fs::read(file).unwrap(), spec));
    }
}
