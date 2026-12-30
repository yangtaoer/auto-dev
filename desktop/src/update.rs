//! Signed Windows updates. Never use a URL, command line or executable name from a server.
use base64::{Engine, engine::general_purpose::STANDARD};
use reqwest::{Client, StatusCode, header};
use rsa::{
    RsaPublicKey,
    pkcs1v15::{Signature, VerifyingKey},
    pkcs8::DecodePublicKey,
    sha2::{Digest, Sha256},
    signature::Verifier,
};
use serde::Deserialize;
use std::{
    fs::{self, File, OpenOptions},
    io::{Seek, Write},
    os::windows::{fs::OpenOptionsExt, process::CommandExt},
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

const MAX_BYTES: u64 = 128 * 1024 * 1024;
const CHECK_INTERVAL: Duration = Duration::from_secs(30);
const MIN_RETRY: Duration = Duration::from_secs(15);
const MAX_RETRY: Duration = Duration::from_secs(120);
#[cfg(not(feature = "local-fixture"))]
const DOMAIN: &str = "AutoDev.Windows.x64.v1";
#[cfg(feature = "local-fixture")]
const DOMAIN: &str = "AutoDev.Windows.fixture.v1";

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Manifest {
    pub version: String,
    pub bytes: u64,
    sha256: String,
    media_offset: u64,
    media_bytes: u64,
    media_sha256: String,
    signature: String,
    // A routing hint cannot select an arbitrary URL or change any signed field.
    #[serde(skip)]
    use_oss: bool,
}

fn version(v: &str) -> Option<(u32, u32, u32)> {
    let (base, beta) = v.split_once("-Beta.")?;
    let (a, b) = base.split_once('.')?;
    let values = (a.parse().ok()?, b.parse().ok()?, beta.parse().ok()?);
    (v == format!("{}.{}-Beta.{}", values.0, values.1, values.2)).then_some(values)
}
fn digest(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}
fn hash_file(file: &mut File) -> Result<String, String> {
    file.rewind().map_err(|_| "无法读取更新文件")?;
    let mut hash = Sha256::new();
    std::io::copy(file, &mut hash).map_err(|_| "文件校验出错")?;
    Ok(format!("{:x}", hash.finalize()))
}
fn signed(data: &Manifest, key: &str) -> Result<(), String> {
    let error = "更新签名校验失败，已停止更新";
    if version(&data.version).is_none()
        || data.bytes > MAX_BYTES
        || data.media_offset == 0
        || data.media_bytes == 0
        || data
            .media_offset
            .checked_add(data.media_bytes)
            .is_none_or(|end| end >= data.bytes)
        || [&data.sha256, &data.media_sha256]
            .iter()
            .any(|s| s.len() != 64 || !s.bytes().all(|b| b.is_ascii_hexdigit()))
    {
        return Err("更新清单格式异常".into());
    }
    let public =
        RsaPublicKey::from_public_key_der(&STANDARD.decode(key.trim()).map_err(|_| error)?)
            .map_err(|_| error)?;
    let sig = STANDARD.decode(&data.signature).map_err(|_| error)?;
    let sig = Signature::try_from(sig.as_slice()).map_err(|_| error)?;
    let message = format!(
        "{DOMAIN}\n{}\n{}\n{}\n{}\n{}\n{}",
        data.version,
        data.bytes,
        data.sha256,
        data.media_offset,
        data.media_bytes,
        data.media_sha256
    );
    VerifyingKey::<Sha256>::new(public)
        .verify(message.as_bytes(), &sig)
        .map_err(|_| error.to_string())
}
impl Manifest {
    fn verify(&self) -> Result<(), String> {
        signed(self, include_str!("../update-key.b64"))
    }
    pub fn caption(&self) -> String {
        format!(
            "{}   ·   {:.1} MB",
            self.version,
            self.bytes as f64 / 1_000_000.
        )
    }
    fn mirror(&self) -> String {
        #[cfg(not(feature = "local-fixture"))]
        let origin = "https://auto-dev-oss.oss-cn-chengdu.aliyuncs.com";
        #[cfg(feature = "local-fixture")]
        let origin = crate::api::ORIGIN;
        format!(
            "{origin}/autodev-static/v1/windows/{}/AutoDev-{}-Windows-x64-Setup.exe",
            self.sha256, self.version
        )
    }
    fn local_film(&self, dir: &Path) -> Option<Vec<u8>> {
        let path = dir.join("login.mjpg");
        if fs::metadata(&path).ok()?.len() != self.media_bytes {
            return None;
        }
        let data = fs::read(path).ok()?;
        (digest(&data) == self.media_sha256).then_some(data)
    }
}
fn client() -> Result<Client, String> {
    Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .connect_timeout(Duration::from_secs(10))
        .read_timeout(Duration::from_secs(45))
        .user_agent(concat!("AutoDev-Update/", env!("CARGO_PKG_VERSION")))
        .build()
        .map_err(|_| "无法初始化更新连接".into())
}
#[derive(Deserialize)]
struct Feed {
    update: Option<Manifest>,
    #[serde(default)]
    windows_oss: bool,
}
async fn check(http: Client) -> Result<Option<Manifest>, String> {
    let mut response = http
        .get(format!("{}/api/desktop/update", crate::api::ORIGIN))
        .header(header::CACHE_CONTROL, "no-cache")
        .timeout(Duration::from_secs(20))
        .send()
        .await
        .and_then(|r| r.error_for_status())
        .map_err(|_| "暂时无法检查更新，请稍后再试")?;
    let mut bytes = vec![];
    while let Some(chunk) = response.chunk().await.map_err(|_| "读取更新清单失败")? {
        if bytes.len() + chunk.len() > 16384 {
            return Err("更新清单过大".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    let feed = serde_json::from_slice::<Feed>(&bytes).map_err(|_| "更新清单格式错误")?;
    let mut info = feed.update.ok_or("尚未发布签名更新包")?;
    info.verify()?;
    info.use_oss = feed.windows_oss;
    Ok((version(&info.version) > version(crate::VERSION.trim())).then_some(info))
}

pub fn install_dir() -> Result<PathBuf, String> {
    let exe = std::env::current_exe().map_err(|_| "无法定位当前程序")?;
    let dir = exe.parent().ok_or("无法定位安装目录")?;
    if !exe.ends_with("AutoDev.exe") || !dir.join("Uninstall.exe").is_file() {
        return Err("当前运行的是便携程序，请先使用官网安装包安装。".into());
    }
    Ok(dir.into())
}

async fn read_part(
    http: &Client,
    url: &str,
    part: std::ops::Range<u64>,
    size: u64,
    progress: &impl Fn(u64),
) -> Result<Vec<u8>, String> {
    let partial = part.start != 0 || part.end != size;
    let mut req = http.get(url).header(header::ACCEPT_ENCODING, "identity");
    let end = part.end - 1;
    if partial {
        req = req.header(header::RANGE, format!("bytes={}-{end}", part.start));
    }
    let mut res = req.send().await.map_err(|_| "下载连接失败，请检查网络")?;
    if partial {
        let range = format!("bytes {}-{end}/{size}", part.start);
        // Only a real 200 indicates that the server ignored Range. On an error
        // response try the other origin without requesting a second full file.
        if res.status() == StatusCode::OK {
            return Err("服务器不支持分段更新".into());
        }
        if res.status() != StatusCode::PARTIAL_CONTENT
            || res
                .headers()
                .get(header::CONTENT_RANGE)
                .and_then(|x| x.to_str().ok())
                != Some(range.as_str())
        {
            return Err("更新分段响应无效".into());
        }
    } else if res.status() != StatusCode::OK {
        return Err("更新文件暂不可用".into());
    }
    let count = (part.end - part.start) as usize;
    let mut data = Vec::with_capacity(count);
    while let Some(chunk) = res.chunk().await.map_err(|_| "下载中断，原版本未改动")? {
        if data.len() + chunk.len() > count {
            return Err("更新文件超出清单长度".into());
        }
        data.extend_from_slice(&chunk);
        progress(part.start + data.len() as u64);
    }
    if data.len() != count {
        return Err("更新文件不完整".into());
    }
    Ok(data)
}

pub struct Ready {
    pub version: String,
    pub reused: u64,
    path: tempfile::TempPath,
    sha256: String,
}
pub async fn download(
    meta: Manifest,
    folder: PathBuf,
    progress: impl Fn(i32),
) -> Result<Ready, String> {
    meta.verify()?;
    if version(&meta.version) <= version(crate::VERSION.trim()) {
        return Err("已是最新版本".into());
    }
    let dir = install_dir()?;
    let http = client()?;
    let url = format!(
        "{}/official/downloads/AutoDev-{}-Windows-x64-Setup.exe",
        crate::api::ORIGIN,
        meta.version
    );
    let last = std::sync::atomic::AtomicI32::new(-1);
    let report = |n| {
        let percent = (n * 99u64 / meta.bytes) as i32;
        if last.swap(percent, std::sync::atomic::Ordering::Relaxed) != percent {
            progress(percent)
        }
    };
    let film = meta.local_film(&dir);
    let (data, reused) = fetch_installation(&http, &meta, &url, film.as_deref(), &report).await?;
    let mut file = tempfile::Builder::new()
        .prefix("AutoDev-")
        .suffix(".exe")
        .tempfile_in(folder)
        .map_err(|_| "无法创建更新文件")?;
    file.write_all(&data)
        .and_then(|_| file.as_file().sync_all())
        .map_err(|_| "保存更新文件失败，请检查磁盘空间")?;
    Ok(Ready {
        version: meta.version,
        path: file.into_temp_path(),
        sha256: meta.sha256,
        reused,
    })
}

async fn fetch_installation(
    http: &Client,
    meta: &Manifest,
    original: &str,
    film: Option<&[u8]>,
    report: &impl Fn(u64),
) -> Result<(Vec<u8>, u64), String> {
    // Never combine bytes from different origins. A bad mirror response or a
    // checksum failure discards the whole attempt before trying the primary.
    if meta.use_oss {
        match fetch_verified(http, meta, &meta.mirror(), film, report).await {
            Ok(verified) => return Ok(verified),
            Err(_) => report(0),
        }
    }
    fetch_verified(http, meta, original, film, report).await
}

async fn fetch_verified(
    http: &Client,
    meta: &Manifest,
    url: &str,
    film: Option<&[u8]>,
    report: &impl Fn(u64),
) -> Result<(Vec<u8>, u64), String> {
    let mut reused = 0;
    let parts = if let Some(film) = film {
        let start = meta.media_offset;
        let end = start + meta.media_bytes;
        match read_part(http, url, 0..start, meta.bytes, report).await {
            Ok(mut data) => {
                data.extend_from_slice(film);
                report(end);
                data.extend(read_part(http, url, end..meta.bytes, meta.bytes, report).await?);
                reused = meta.media_bytes;
                Some(data)
            }
            Err(e) if e == "服务器不支持分段更新" => None,
            Err(e) => return Err(e),
        }
    } else {
        None
    };
    let data = match parts {
        Some(d) => d,
        None => read_part(http, url, 0..meta.bytes, meta.bytes, report).await?,
    };
    if !data.starts_with(b"MZ") || data.len() as u64 != meta.bytes || digest(&data) != meta.sha256 {
        return Err("更新文件校验失败，原版本未改动".into());
    }
    Ok((data, reused))
}

impl Ready {
    pub fn start(self) -> Result<(), String> {
        let dir = install_dir()?;
        if version(&self.version) <= version(crate::VERSION.trim()) {
            return Err("不能回退到旧版".into());
        }
        // No concurrent writer or rename between verification and CreateProcess.
        let mut file = OpenOptions::new()
            .read(true)
            .share_mode(1)
            .open(&self.path)
            .map_err(|_| "无法打开更新包")?;
        if hash_file(&mut file)? != self.sha256 {
            return Err("更新包已发生变化，请重新下载".into());
        }
        Command::new(self.path.as_os_str())
            .current_dir(&dir)
            .args(["/S", "/AUTODEVUPDATE"])
            // NSIS requires /D= unquoted as the very last argument, including spaces.
            .raw_arg(format!("/D={}", dir.display()))
            .spawn()
            .map_err(|_| "无法启动安装程序，原版本未改动")?;
        let _ = self.path.keep();
        Ok(())
    }
}
use crate::Desk;
use std::{
    sync::mpsc::{Receiver, Sender, channel},
    time::Instant,
};
use tokio::{runtime::Runtime, task::AbortHandle};

enum State {
    Idle,
    Checking,
    Checked,
    Receiving(Manifest, i32, AbortHandle),
    Ready(Ready),
    Failed(String),
}
enum Event {
    Checked(Result<Option<Manifest>, String>),
    Progress(u64, i32),
    Staged(u64, Result<Ready, String>),
}
pub struct Center {
    state: State,
    tx: Sender<Event>,
    rx: Receiver<Event>,
    serial: u64,
    next: Instant,
    retry: Duration,
    checking: bool,
    http: Option<Client>,
    dirty: bool,
    latest: Option<Manifest>,
}
impl Center {
    pub fn new(home: &Path) -> Self {
        let dir = home.join("Updates");
        if let Ok(entries) = fs::read_dir(&dir) {
            for file in entries.flatten() {
                let name = file.file_name().to_string_lossy().into_owned();
                if name.starts_with("AutoDev-")
                    && name.ends_with(".exe")
                    && file.file_type().is_ok_and(|t| t.is_file())
                {
                    let _ = fs::remove_file(file.path());
                }
            }
        }
        let (tx, rx) = channel();
        Self {
            tx,
            rx,
            serial: 0,
            next: Instant::now(),
            retry: MIN_RETRY,
            checking: false,
            http: None,
            state: State::Idle,
            dirty: true,
            latest: None,
        }
    }
    pub fn target(&self) -> &str {
        match &self.state {
            State::Receiving(m, ..) => &m.version,
            _ => self.latest.as_ref().map_or("", |m| m.version.as_str()),
        }
    }
    fn probe(&mut self, rt: &Runtime, manual: bool) {
        // One updater for all windows, independent of login, tray and animation.
        // A background request must not replace an actionable button with a spinner.
        if manual || matches!(self.state, State::Idle) {
            self.state = State::Checking;
            self.dirty = true;
        }
        if self.checking {
            return;
        }
        self.checking = true;
        if self.http.is_none() {
            self.http = client().ok();
        }
        let http = self.http.clone();
        let sender = self.tx.clone();
        rt.spawn(async move {
            let result = match http {
                Some(http) => check(http).await,
                None => Err("无法初始化更新连接".into()),
            };
            let _ = sender.send(Event::Checked(result));
        });
    }
    fn checked(&mut self, result: Result<Option<Manifest>, String>, now: Instant) {
        self.checking = false;
        let incoming = match result {
            Ok(offer) => {
                self.next = now + CHECK_INTERVAL;
                self.retry = MIN_RETRY;
                offer
            }
            Err(error) => {
                self.next = now + self.retry;
                self.retry = (self.retry * 2).min(MAX_RETRY);
                if matches!(self.state, State::Checking | State::Idle)
                    || (self.latest.is_none() && matches!(self.state, State::Checked))
                {
                    self.state = State::Failed(error);
                    self.dirty = true;
                }
                return;
            }
        };
        if matches!(self.state, State::Receiving(..) | State::Ready(_)) {
            // Finish the user's transfer against its pinned manifest. A later
            // version can be offered without cancelling or auto-installing it.
            if let Some(m) = incoming
                && version(&m.version) > self.latest.as_ref().and_then(|v| version(&v.version))
            {
                self.latest = Some(m);
                self.dirty = true;
            }
            return;
        }
        let changed =
            incoming.as_ref().map(|m| &m.version) != self.latest.as_ref().map(|m| &m.version);
        self.latest = incoming;
        if changed || !matches!(self.state, State::Checked) {
            self.state = State::Checked;
            self.dirty = true;
        }
    }
    pub fn tick(&mut self, rt: &Runtime) -> bool {
        let now = Instant::now();
        while let Ok(event) = self.rx.try_recv() {
            match event {
                Event::Checked(result) => self.checked(result, now),
                Event::Progress(n, p) if n == self.serial => {
                    if let State::Receiving(_, value, _) = &mut self.state {
                        *value = p;
                        self.dirty = true;
                    }
                }
                Event::Staged(n, result) if n == self.serial => {
                    self.dirty = true;
                    self.state = match result {
                        Ok(ready) => State::Ready(ready),
                        // The failed request belongs to the previous release.
                        // A newer verified offer is already actionable.
                        Err(_)
                            if matches!(
                                (&self.state, &self.latest),
                                (State::Receiving(active, ..), Some(next))
                                    if version(&next.version) > version(&active.version)
                            ) =>
                        {
                            State::Checked
                        }
                        Err(e) => State::Failed(e),
                    }
                }
                _ => {}
            }
        }
        if !self.checking && now >= self.next {
            self.probe(rt, false);
        }
        std::mem::take(&mut self.dirty)
    }
    fn download_offer(&self) -> Option<&Manifest> {
        self.latest.as_ref().filter(|m| match &self.state {
            State::Checked => true,
            State::Ready(r) => version(&m.version) > version(&r.version),
            _ => false,
        })
    }
    pub fn paint(&self, ui: &Desk) {
        let (heading, body, button, percent) = if let Some(m) = self.download_offer() {
            (
                format!("有新版本 {}", m.version),
                format!(
                    "完整包 {:.1} MB。优先复用已有动画，核验签名和文件后再安装。",
                    m.bytes as f64 / 1_000_000.
                ),
                "下载更新",
                -1,
            )
        } else {
            match &self.state {
                State::Idle | State::Checking => (
                    "正在检查更新".to_owned(),
                    "正在连接 AutoDev 发布服务。".to_owned(),
                    "",
                    -1,
                ),
                State::Checked => (
                    "已是最新版本".into(),
                    "当前工作台与已发布版本一致。".into(),
                    "重新检查",
                    -1,
                ),
                State::Receiving(m, p, _) => (
                    format!("正在下载   {p}%"),
                    format!("{}    ·    可关闭此窗口继续工作。", m.caption()),
                    "取消下载",
                    *p,
                ),
                State::Ready(r) => (
                    format!("{} 已就绪", r.version),
                    format!(
                        "签名与文件校验通过。{}重启将关闭所有工作台窗口，保留安装位置和登录偏好。",
                        if r.reused > 0 {
                            format!("已复用 {:.1} MB 本地动画。", r.reused as f64 / 1_000_000.)
                        } else {
                            String::new()
                        }
                    ),
                    "重启并安装",
                    100,
                ),
                State::Failed(e) => ("暂时无法更新".into(), e.clone(), "重试", -1),
            }
        };
        ui.set_update_version(self.target().into());
        ui.set_update_heading(heading.into());
        ui.set_update_details(body.into());
        ui.set_update_button(button.into());
        ui.set_update_percent(percent);
    }
    pub fn act(
        &mut self,
        rt: &Runtime,
        blocked: bool,
        download_dir: Option<&Path>,
    ) -> Result<bool, String> {
        self.dirty = true;
        if let Some(m) = self.download_offer().cloned() {
            let meta = m.clone();
            let sender = self.tx.clone();
            let folder = crate::shell::download_dir(download_dir)?;
            fs::create_dir_all(&folder).map_err(|_| "无法打开更新目录")?;
            self.serial += 1;
            let serial = self.serial;
            let task = rt.spawn(async move {
                let result = download(meta, folder, |p| {
                    let _ = sender.send(Event::Progress(serial, p));
                })
                .await;
                let _ = sender.send(Event::Staged(serial, result));
            });
            self.state = State::Receiving(m, 0, task.abort_handle());
            return Ok(false);
        }
        match &self.state {
            State::Idle | State::Failed(_) | State::Checked => self.probe(rt, true),
            State::Checking => {}
            State::Receiving(_, _, worker) => {
                worker.abort();
                self.serial += 1;
                self.state = State::Checked;
            }
            State::Ready(_) => {
                if blocked {
                    return Err("请先处理其他窗口中的表单和未完成的下载，再重启。".into());
                }
                if let State::Ready(ready) = std::mem::replace(&mut self.state, State::Idle) {
                    match ready.start() {
                        Ok(()) => return Ok(true),
                        Err(e) => self.state = State::Failed(e),
                    }
                }
            }
        }
        Ok(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rsa::{
        RsaPrivateKey,
        pkcs1v15::SigningKey,
        pkcs8::EncodePublicKey,
        signature::{SignatureEncoding, Signer},
    };
    #[test]
    fn offer_survives_recheck_but_is_cleared_on_current() {
        let folder = tempfile::tempdir().unwrap();
        let mut center = Center::new(folder.path());
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        center.next = Instant::now() + Duration::from_secs(3600);
        let mut meta: Manifest = serde_json::from_value(serde_json::json!({
            "version":"1.2-Beta.3","bytes":1024,"media_offset":320,"media_bytes":100,
            "sha256":"a".repeat(64),"media_sha256":"b".repeat(64),"signature":"test"
        }))
        .unwrap();
        assert!(!meta.use_oss);
        meta.use_oss = true;
        assert!(meta.mirror().ends_with(&format!(
            "/autodev-static/v1/windows/{}/AutoDev-1.2-Beta.3-Windows-x64-Setup.exe",
            meta.sha256
        )));
        center.tx.send(Event::Checked(Ok(Some(meta)))).unwrap();
        assert!(center.tick(&rt));
        assert_eq!(center.target(), "1.2-Beta.3");
        let offer = center.latest.as_ref().unwrap().clone();
        center.probe(&rt, false);
        assert!(center.checking);
        assert_eq!(center.download_offer().unwrap().version, offer.version);
        center
            .tx
            .send(Event::Checked(Err("offline".into())))
            .unwrap();
        assert!(
            !center.tick(&rt),
            "no repaint or flicker for a retained offer"
        );
        assert_eq!(center.target(), "1.2-Beta.3");
        assert_eq!(center.download_offer().unwrap().sha256, offer.sha256);
        center.tx.send(Event::Checked(Ok(None))).unwrap();
        assert!(center.tick(&rt));
        assert!(center.target().is_empty());
    }

    #[test]
    fn polling_runs_after_startup_with_bounded_retries_and_no_overlap() {
        let folder = tempfile::tempdir().unwrap();
        let mut center = Center::new(folder.path());
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        center.tick(&rt);
        assert!(center.checking);
        assert!(!center.tick(&rt));
        let now = Instant::now();
        for seconds in [15, 30, 60, 120, 120] {
            center.checked(Err("offline".into()), now);
            assert_eq!(center.next, now + Duration::from_secs(seconds));
        }
        center.checked(Ok(None), now);
        assert_eq!(center.next, now + Duration::from_secs(30));
        assert_eq!(center.retry, MIN_RETRY);
        center.next = now;
        center.tick(&rt);
        assert!(center.checking);
        assert!(matches!(center.state, State::Checked));
    }

    #[test]
    fn checks_do_not_interrupt_a_transfer_or_remove_a_verified_installer() {
        let folder = tempfile::tempdir().unwrap();
        let mut center = Center::new(folder.path());
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        let mut info: Manifest = serde_json::from_value(serde_json::json!({
            "version":"1.8-Beta.9","bytes":1024,"media_offset":320,"media_bytes":100,
            "sha256":"a".repeat(64),"media_sha256":"b".repeat(64),"signature":"test"
        }))
        .unwrap();
        let now = Instant::now();
        center.checked(Ok(Some(info.clone())), now);
        center.state = State::Receiving(info.clone(), 44, rt.spawn(async {}).abort_handle());
        center.checked(Ok(None), now);
        center.checked(Err("timeout".into()), now);
        assert!(matches!(center.state, State::Receiving(_, 44, _)));
        assert_eq!(center.target(), "1.8-Beta.9");
        let path = tempfile::NamedTempFile::new_in(folder.path())
            .unwrap()
            .into_temp_path();
        center.state = State::Ready(Ready {
            version: info.version.clone(),
            reused: 100,
            path,
            sha256: info.sha256.clone(),
        });
        center.checked(Ok(Some(info.clone())), now);
        assert!(center.download_offer().is_none());
        info.version = "1.8-Beta.10".into();
        center.checked(Ok(Some(info)), now);
        assert_eq!(center.download_offer().unwrap().version, "1.8-Beta.10");
        assert!(matches!(center.state, State::Ready(_)));
    }

    #[test]
    fn newer_offer_survives_a_failed_older_transfer() {
        let folder = tempfile::tempdir().unwrap();
        let mut center = Center::new(folder.path());
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        let mut info: Manifest = serde_json::from_value(serde_json::json!({
            "version":"1.8-Beta.9","bytes":1024,"media_offset":320,"media_bytes":100,
            "sha256":"a".repeat(64),"media_sha256":"b".repeat(64),"signature":"test"
        }))
        .unwrap();
        let now = Instant::now();
        center.checked(Ok(Some(info.clone())), now);
        center.state = State::Receiving(info.clone(), 44, rt.spawn(async {}).abort_handle());
        info.version = "1.8-Beta.10".into();
        center.checked(Ok(Some(info)), now);
        assert_eq!(center.target(), "1.8-Beta.9");
        center
            .tx
            .send(Event::Staged(center.serial, Err("offline".into())))
            .unwrap();
        assert!(center.tick(&rt));
        assert_eq!(center.download_offer().unwrap().version, "1.8-Beta.10");
    }

    #[cfg(not(feature = "local-fixture"))]
    #[tokio::test]
    #[ignore = "requires an already published OSS mirror and network access"]
    async fn public_mirror_reassembles_the_signed_installer() {
        let site = Path::new(env!("CARGO_MANIFEST_DIR")).join("../app/official_site/releases.json");
        let catalog: serde_json::Value = serde_json::from_slice(&fs::read(site).unwrap()).unwrap();
        let info: Manifest = serde_json::from_value(catalog["windows_update"].clone()).unwrap();
        info.verify().unwrap();
        assert_eq!(info.mirror(), catalog["windows_oss"]);
        let http = client().unwrap();
        let url = info.mirror();
        let start = info.media_offset;
        let end = start + info.media_bytes;
        let media = read_part(&http, &url, start..end, info.bytes, &|_| {})
            .await
            .unwrap();
        assert_eq!(digest(&media), info.media_sha256);
        let (complete, reused) = fetch_verified(&http, &info, &url, Some(&media), &|_| {})
            .await
            .unwrap();
        assert_eq!(reused, info.media_bytes);
        assert_eq!(digest(&complete), info.sha256);
    }

    #[test]
    fn versions_are_numeric_and_strict() {
        assert!(version("1.0-Beta.107") > version("1.0-Beta.99"));
        for v in ["v1", "1.0-Beta.01", "1.0-Beta.2/../../x", "1.0-Beta.-2"] {
            assert_eq!(version(v), None)
        }
    }
    #[test]
    fn signature_binds_the_file_and_both_ranges() {
        let private = RsaPrivateKey::new(&mut rand::rngs::OsRng, 2048).unwrap();
        let key = STANDARD.encode(
            private
                .to_public_key()
                .to_public_key_der()
                .unwrap()
                .as_bytes(),
        );
        let mut m = Manifest {
            version: "1.2-Beta.3".into(),
            use_oss: true,
            bytes: 1000,
            sha256: "a".repeat(64),
            media_bytes: 333,
            media_offset: 25,
            media_sha256: "b".repeat(64),
            signature: String::new(),
        };
        let body = format!(
            "{DOMAIN}\n1.2-Beta.3\n1000\n{}\n25\n333\n{}",
            m.sha256, m.media_sha256
        );
        m.signature = STANDARD.encode(
            SigningKey::<Sha256>::new(private)
                .sign(body.as_bytes())
                .to_vec(),
        );
        assert!(signed(&m, &key).is_ok());
        assert!(m.verify().is_err());
        let mut tampered = m.clone();
        tampered.sha256 = "c".repeat(64);
        assert!(signed(&tampered, &key).is_err());
        m.media_offset += 1;
        assert!(signed(&m, &key).is_err());
        m.media_offset = u64::MAX;
        assert!(signed(&m, &key).is_err());
    }
}
