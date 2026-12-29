//! All local state belongs to the current Windows user. Only a session, never a password, goes in Credential Manager.
use rusqlite::{Connection, params};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    path::Path,
    ptr::{null, null_mut},
    time::{SystemTime, UNIX_EPOCH},
};
use windows_sys::Win32::{
    Foundation::{ERROR_NOT_FOUND, GetLastError, LocalFree},
    Security::{Credentials::*, Cryptography::*},
};

#[derive(Clone, Serialize, Deserialize)]
pub struct Session {
    pub token: String,
    pub id: u64,
    pub name: String,
    pub admin: bool,
    pub remembered: bool,
    pub last_online: u64,
    #[serde(default)]
    pub permissions: Value,
    #[serde(default)]
    pub revision: u64,
    #[serde(default)]
    pub appearance: Value,
}
pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}
impl Session {
    pub fn verified(token: String, user: &Value, remembered: bool) -> Option<Self> {
        let role = user["role"].as_str()?;
        if !matches!(role, "pm" | "admin")
            || token.is_empty()
            || !token
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_-.".contains(&b))
        {
            return None;
        }
        Some(Self {
            token,
            id: user["id"].as_u64()?,
            name: user["display_name"].as_str()?.into(),
            admin: role == "admin",
            remembered,
            last_online: now(),
            permissions: user["permissions"].clone(),
            revision: user["permission_revision"].as_u64().unwrap_or_default(),
            appearance: user["appearance"].clone(),
        })
    }
    pub fn can(&self, key: &str) -> bool {
        match key {
            "" => true,
            "tasks" => self.can("requests") || self.can("dashboard"),
            _ => self.permissions[key] != false,
        }
    }
    pub fn scope(&self) -> String {
        format!("{}:{}", self.id, if self.admin { "admin" } else { "pm" })
    }
    pub fn offline_allowed(&self) -> bool {
        self.remembered
            && now()
                .checked_sub(self.last_online)
                .is_some_and(|s| s <= 7 * 86400)
    }
}

pub struct Vault(Vec<u16>);
impl Vault {
    pub fn new(target: &str) -> Self {
        Self(target.encode_utf16().chain([0]).collect())
    }
    pub fn read(&self) -> Option<Session> {
        let mut raw = null_mut();
        unsafe {
            if CredReadW(self.0.as_ptr(), CRED_TYPE_GENERIC, 0, &mut raw) == 0 {
                return None;
            }
            let c = &*raw;
            let value = if c.CredentialBlob.is_null() {
                None
            } else {
                let buf =
                    std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize);
                serde_json::from_slice::<Session>(buf).ok()
            };
            CredFree(raw.cast());
            value.filter(|s| s.remembered)
        }
    }
    pub fn save(&self, session: &Session) -> bool {
        if !session.remembered {
            return self.clear();
        }
        let Ok(mut bytes) = serde_json::to_vec(session) else {
            return false;
        };
        let credential = CREDENTIALW {
            Type: CRED_TYPE_GENERIC,
            TargetName: self.0.as_ptr().cast_mut(),
            CredentialBlobSize: bytes.len() as u32,
            CredentialBlob: bytes.as_mut_ptr(),
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            ..Default::default()
        };
        let ok = unsafe { CredWriteW(&credential, 0) != 0 };
        bytes.fill(0);
        ok
    }
    pub fn clear(&self) -> bool {
        unsafe {
            CredDeleteW(self.0.as_ptr(), CRED_TYPE_GENERIC, 0) != 0
                || GetLastError() == ERROR_NOT_FOUND
        }
    }
}

fn protect(bytes: &[u8], scope: &str, encrypt: bool) -> Option<Vec<u8>> {
    let data = CRYPT_INTEGER_BLOB {
        cbData: bytes.len().try_into().ok()?,
        pbData: bytes.as_ptr().cast_mut(),
    };
    let entropy = CRYPT_INTEGER_BLOB {
        cbData: scope.len().try_into().ok()?,
        pbData: scope.as_ptr().cast_mut(),
    };
    let mut result = CRYPT_INTEGER_BLOB::default();
    unsafe {
        let ok = if encrypt {
            CryptProtectData(
                &data,
                null(),
                &entropy,
                null(),
                null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut result,
            )
        } else {
            CryptUnprotectData(
                &data,
                null_mut(),
                &entropy,
                null(),
                null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut result,
            )
        };
        if ok == 0 || result.pbData.is_null() {
            return None;
        }
        let copy = std::slice::from_raw_parts(result.pbData, result.cbData as usize).to_vec();
        LocalFree(result.pbData.cast());
        Some(copy)
    }
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Preferences {
    pub download_dir: Option<std::path::PathBuf>,
    pub compact_menu: bool,
    pub popup: bool,
    pub reduced_motion: bool,
    pub eco_motion: bool,
    pub voice: bool,
    pub sound: bool,
    pub quiet_nights: bool,
    pub volume: u8,
    pub tray: bool,
    pub color: String,
}
impl Default for Preferences {
    fn default() -> Self {
        Self {
            download_dir: None,
            compact_menu: false,
            popup: true,
            reduced_motion: false,
            eco_motion: false,
            voice: false,
            sound: false,
            quiet_nights: false,
            volume: 65,
            tray: false,
            color: "#133e36".into(),
        }
    }
}

// Desktop playback belongs to the Windows profile and account scope.
// Keep the existing booleans on disk, including explicit pause/eco choices
// made before desktop playback was decoupled from web appearance.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum DesktopMotion {
    Full,
    Eco,
    Still,
}

impl DesktopMotion {
    pub fn key(self) -> &'static str {
        match self {
            Self::Full => "full",
            Self::Eco => "eco",
            Self::Still => "static",
        }
    }
}
impl Preferences {
    pub fn motion(&self) -> DesktopMotion {
        if self.reduced_motion {
            DesktopMotion::Still
        } else if self.eco_motion {
            DesktopMotion::Eco
        } else {
            DesktopMotion::Full
        }
    }
    pub fn set_motion(&mut self, mode: DesktopMotion) {
        self.reduced_motion = mode == DesktopMotion::Still;
        self.eco_motion = mode == DesktopMotion::Eco;
    }
    pub fn audible(&self, hour: u32) -> bool {
        self.volume > 0 && (!self.quiet_nights || (8..22).contains(&hour))
    }
}

pub struct Store(Connection);
impl Store {
    pub fn open(path: &Path) -> rusqlite::Result<Self> {
        let c = Connection::open(path)?;
        c.execute_batch("PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS snapshots(scope TEXT,route TEXT,saved INTEGER,body BLOB,PRIMARY KEY(scope,route));
            CREATE TABLE IF NOT EXISTS preferences(scope TEXT PRIMARY KEY,body TEXT NOT NULL);
            DELETE FROM snapshots WHERE saved < strftime('%s','now')-604800;")?;
        Ok(Self(c))
    }
    pub fn prefs(&self, scope: &str) -> Preferences {
        self.0
            .query_row("SELECT body FROM preferences WHERE scope=?", [scope], |r| {
                r.get::<_, String>(0)
            })
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }
    pub fn save_prefs(&self, scope: &str, value: &Preferences) -> bool {
        self.0
            .execute(
                "INSERT OR REPLACE INTO preferences VALUES(?,?)",
                params![scope, serde_json::to_string(value).unwrap()],
            )
            .is_ok()
    }
    pub fn save(&self, session: &Session, route: &str, value: &Value) {
        if !session.remembered || !cacheable(route) {
            return;
        }
        let Ok(bytes) = serde_json::to_vec(value) else {
            return;
        };
        if bytes.len() > 4 * 1024 * 1024 {
            return;
        }
        let scope = session.scope();
        let Some(encrypted) = protect(&bytes, &scope, true) else {
            return;
        };
        let _ = self.0.execute(
            "INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?)",
            params![scope, route, now() as i64, encrypted],
        );
        let _=self.0.execute("DELETE FROM snapshots WHERE rowid IN (SELECT rowid FROM snapshots ORDER BY saved DESC, rowid DESC LIMIT -1 OFFSET 72)",[]);
    }
    pub fn read(&self, session: &Session, route: &str) -> Option<(u64, Value)> {
        if !session.offline_allowed() || !cacheable(route) {
            return None;
        }
        let scope = session.scope();
        let (time, bytes) = self
            .0
            .query_row(
                "SELECT saved,body FROM snapshots WHERE scope=? AND route=? AND saved>=?",
                params![scope, route, now().saturating_sub(604800) as i64],
                |r| Ok((r.get::<_, i64>(0)? as u64, r.get::<_, Vec<u8>>(1)?)),
            )
            .ok()?;
        let decrypted = protect(&bytes, &scope, false)?;
        Some((time, serde_json::from_slice(&decrypted).ok()?))
    }
    pub fn purge(&self) {
        let _ = self.0.execute("DELETE FROM snapshots", []);
    }
}

// Only cache reads with no user-supplied search terms, conversations, live streams or administration data.
fn cacheable(route: &str) -> bool {
    route == "/api/dashboard?compact=1"
        || route == "/api/delivery-records?page_size=40&compact=true"
        || ["/api/requests/", "/api/intakes/", "/api/system-releases/"]
            .iter()
            .any(|prefix| {
                route
                    .strip_prefix(prefix)
                    .is_some_and(|id| uuid::Uuid::parse_str(id).is_ok())
            })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn desktop_motion_is_full_by_default_and_preserves_per_account_opt_out() {
        let store = Store::open(Path::new(":memory:")).unwrap();
        let mut prefs: Preferences = serde_json::from_value(json!({"volume":46})).unwrap();
        assert_eq!(prefs.motion(), DesktopMotion::Full);
        for mode in [
            DesktopMotion::Eco,
            DesktopMotion::Still,
            DesktopMotion::Full,
        ] {
            prefs.set_motion(mode);
            assert!(store.save_prefs("1:admin", &prefs));
            let saved = store.prefs("1:admin");
            assert_eq!(saved.motion(), mode);
            assert_eq!(store.prefs("2:pm").motion(), DesktopMotion::Full);
            assert_eq!(saved.volume, 46);
        }
        let old: Preferences =
            serde_json::from_value(json!({"reduced_motion":true,"eco_motion":true})).unwrap();
        assert_eq!(old.motion(), DesktopMotion::Still);
    }
    #[test]
    fn legacy_preferences_and_night_boundaries() {
        let mut p: Preferences =
            serde_json::from_value(json!({"voice":true,"popup":false})).unwrap();
        assert!(p.voice && !p.popup && !p.sound && p.audible(23));
        assert_eq!(p.volume, 65);
        p.quiet_nights = true;
        assert!(!p.audible(22) && !p.audible(0) && !p.audible(7));
        assert!(p.audible(8) && p.audible(21));
        let store = Store::open(Path::new(":memory:")).unwrap();
        p.sound = true;
        p.volume = 35;
        assert!(store.save_prefs("pm", &p));
        assert!(store.prefs("pm").sound && store.prefs("pm").quiet_nights);
        assert_eq!(store.prefs("pm").volume, 35);
        assert!(!store.prefs("admin").sound);
    }
    #[test]
    fn download_directory_is_per_account_and_legacy_profiles_use_windows_default() {
        let store = Store::open(Path::new(":memory:")).unwrap();
        let mut prefs: Preferences = serde_json::from_value(json!({"volume":72})).unwrap();
        assert!(prefs.download_dir.is_none());
        let custom = std::env::temp_dir().join("研发交付");
        prefs.download_dir = Some(custom.clone());
        assert!(store.save_prefs("1:admin", &prefs));
        let saved = store.prefs("1:admin");
        assert_eq!(
            crate::shell::download_dir(saved.download_dir.as_deref()).unwrap(),
            custom
        );
        assert!(store.prefs("2:pm").download_dir.is_none());
        assert!(crate::shell::download_dir(Some(Path::new("../invalid"))).is_err());
    }

    #[test]
    fn vault_and_cache_are_scoped_revocable_and_protected() {
        let tmp = std::env::temp_dir().join(format!("{}.db", uuid::Uuid::new_v4()));
        let vault = Vault::new(&format!("AutoDev.Workspace.Test.{}", uuid::Uuid::new_v4()));
        let mut s = Session::verified(
            "test-token".into(),
            &json!({"id":42,"role":"pm","display_name":"测试"}),
            true,
        )
        .unwrap();
        assert!(vault.save(&s));
        assert_eq!(vault.read().unwrap().token, s.token);
        assert!(vault.clear());
        assert!(vault.read().is_none());
        let store = Store::open(&tmp).unwrap();
        let route = "/api/dashboard?compact=1";
        let snapshot = json!({"title":"private-test-report"});
        store.save(&s, route, &snapshot);
        assert_eq!(store.read(&s, route).unwrap().1, snapshot);
        assert!(
            !String::from_utf8_lossy(&std::fs::read(&tmp).unwrap()).contains("private-test-report")
        );
        s.admin = true;
        assert!(store.read(&s, route).is_none());
        s.admin = false;
        s.id += 1;
        assert!(store.read(&s, route).is_none());
        s.id -= 1;
        assert!(!cacheable("/api/me/story-pat"));
        assert!(!cacheable("/api/users"));
        assert!(!cacheable("/api/requests/x/devcore-watch/1"));
        s.last_online = 0;
        assert!(store.read(&s, route).is_none());
        s.last_online = now();
        store.purge();
        assert!(store.read(&s, route).is_none());
        s.remembered = false;
        assert!(vault.save(&s));
        assert!(vault.read().is_none());
        drop(store);
        std::fs::remove_file(tmp).unwrap();
    }
}
