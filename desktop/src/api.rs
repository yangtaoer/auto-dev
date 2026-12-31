//! The endpoint is fixed in the binary. Only API requests can carry the session cookie.
use crate::storage::Session;
use reqwest::{Client, Method, RequestBuilder, Response, Url, header, multipart};
use serde_json::{Value, json};
use std::{path::PathBuf, time::Duration};
use tokio::io::AsyncWriteExt;

#[cfg(not(feature = "local-fixture"))]
pub(crate) const ORIGIN: &str = "https://auto.yangtaoer.com.cn";
#[cfg(feature = "local-fixture")]
pub(crate) const ORIGIN: &str = "http://127.0.0.1:28941";

#[derive(Debug)]
pub enum Error {
    Offline,
    Unauthorized,
    Conflict { path: String, message: String },
    Message(String),
}
impl Error {
    pub fn text(self) -> String {
        match self {
            Self::Offline => "无法连接工作台，请检查网络。".into(),
            Self::Unauthorized => "登录已失效，请重新登录。".into(),
            Self::Message(m) | Self::Conflict { message: m, .. } => m,
        }
    }
}
type Result<T> = std::result::Result<T, Error>;

#[derive(Clone)]
pub struct Api {
    client: Client,
    token: String,
}
impl Api {
    pub fn new() -> Self {
        let client = Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .user_agent(concat!("AutoDev-Workspace/", env!("CARGO_PKG_VERSION")))
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(9))
            .read_timeout(Duration::from_secs(35))
            .build()
            .expect("Windows TLS");
        Self {
            client,
            token: String::new(),
        }
    }
    pub fn authenticated(&self, session: &Session) -> Self {
        Self {
            client: self.client.clone(),
            token: session.token.clone(),
        }
    }
    fn url(path: &str) -> Result<Url> {
        if path.starts_with("/api/")
            && !path.contains(['\\', '#', '\n', '\r'])
            && let Ok(url) = Url::parse(&format!("{ORIGIN}{path}"))
            && url.path().starts_with("/api/")
            && !url.path().starts_with("/api/runner/")
        {
            return Ok(url);
        }
        Err(Error::Message("接口地址不正确".into()))
    }
    fn request(&self, method: Method, path: &str) -> Result<RequestBuilder> {
        let mut req = self.client.request(method, Self::url(path)?);
        if !self.token.is_empty() {
            let mut cookie =
                header::HeaderValue::from_str(&format!("autodev_session={}", self.token))
                    .map_err(|_| Error::Unauthorized)?;
            cookie.set_sensitive(true);
            req = req.header(header::COOKIE, cookie);
        }
        Ok(req)
    }
    async fn login_response(response: Response, remember: bool) -> Result<Session> {
        let token = response
            .headers()
            .get_all(header::SET_COOKIE)
            .iter()
            .filter_map(|h| h.to_str().ok())
            .find_map(|s| s.strip_prefix("autodev_session=")?.split(';').next())
            .map(str::to_owned);
        let body = decode(response, true).await?;
        Session::verified(token.unwrap_or_default(), &body["user"], remember)
            .ok_or_else(|| Error::Message("登录结果缺少会话或账号信息".into()))
    }
    pub async fn login(&self, name: String, password: String, remember: bool) -> Result<Session> {
        let response = self
            .request(Method::POST, "/api/desktop/login")?
            .json(&json!({"username":name.trim(),"password":password,"remember":remember}))
            .timeout(Duration::from_secs(18))
            .send()
            .await
            .map_err(|_| Error::Offline)?;
        Self::login_response(response, remember).await
    }
    pub async fn get(&self, path: &str) -> Result<Value> {
        let response = self
            .request(Method::GET, path)?
            .timeout(Duration::from_secs(30))
            .send()
            .await
            .map_err(|_| Error::Offline)?;
        if matches!(response.status().as_u16(), 502..=504) {
            return Err(Error::Offline);
        }
        decode(response, false).await
    }
    pub async fn dictate(
        &self,
        mut frames: tokio::sync::mpsc::UnboundedReceiver<Vec<u8>>,
        preview: impl Fn(String),
    ) -> Result<String> {
        use futures_util::{SinkExt, StreamExt};
        use tokio_tungstenite::{
            connect_async,
            tungstenite::{Message, client::IntoClientRequest},
        };
        let url = format!("{}/api/voice/live", ORIGIN.replacen("http", "ws", 1));
        let mut req = url.into_client_request().map_err(|_| Error::Offline)?;
        let mut cookie = header::HeaderValue::from_str(&format!("autodev_session={}", self.token))
            .map_err(|_| Error::Unauthorized)?;
        cookie.set_sensitive(true);
        req.headers_mut().insert(header::COOKIE, cookie);
        let mut pcm = Vec::new();
        let live=async {
            let (mut socket,_)=tokio::time::timeout(Duration::from_secs(7),connect_async(req))
                .await.map_err(|_|Error::Offline)?.map_err(|_|Error::Offline)?;
            let mut finishing=false;
            let mut deadline=tokio::time::Instant::now()+Duration::from_secs(135);
            loop {
                tokio::select!{
                    packet=frames.recv(),if !finishing=>{
                        let message=if let Some(bytes)=packet {
                            pcm.extend_from_slice(&bytes);
                            Message::Binary(bytes.into())
                        } else {
                            finishing=true;
                            deadline=tokio::time::Instant::now()+Duration::from_secs(22);
                            Message::Text("finish".into())
                        };
                        tokio::time::timeout(Duration::from_secs(5),socket.send(message))
                            .await.map_err(|_|Error::Offline)?.map_err(|_|Error::Offline)?;
                    }
                    reply=socket.next()=>{
                        let msg=reply.ok_or(Error::Offline)?.map_err(|_|Error::Offline)?;
                        if msg.is_close(){return Err(Error::Offline);}
                        if let Message::Text(line)=msg {
                            let body:Value=serde_json::from_str(&line).map_err(|_|Error::Offline)?;
                            let text=body["text"].as_str().unwrap_or_default();
                            match body["type"].as_str() {
                                Some("partial")=>preview(text.to_owned()),
                                Some("final") if finishing && !text.trim().is_empty()=>return Ok(text.to_owned()),
                                Some("error")=>return Err(Error::Message("没有识别到语音，请重试。".into())),
                                Some("fallback")=>return Err(Error::Offline),
                                _=>{}
                            }
                        }
                    }
                    _=tokio::time::sleep_until(deadline)=>return Err(Error::Offline),
                }
            }
        }.await;
        if !matches!(live, Err(Error::Offline)) {
            return live;
        }
        // Keep the whole utterance for an interrupted stream. Cancellation aborts
        // this task before closing the channel and never initiates this request.
        while let Some(bytes) = frames.recv().await {
            pcm.extend(bytes);
        }
        self.transcribe(crate::dictation::wav(&pcm)).await
    }
    async fn transcribe(&self, data: Vec<u8>) -> Result<String> {
        let response = self
            .request(Method::POST, "/api/voice/transcribe")?
            .header(header::CONTENT_TYPE, "audio/wav")
            .body(data)
            .timeout(Duration::from_secs(95))
            .send()
            .await
            .map_err(|_| Error::Offline)?;
        let result = decode(response, false).await?;
        result["text"]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .map(str::to_owned)
            .ok_or_else(|| Error::Message("没有识别到语音，请重试。".into()))
    }
    pub async fn voice(&self, cue: &str, voice: Option<String>) -> Result<Vec<u8>> {
        self.audio("/api/voice/play", json!({"cue":cue,"voice":voice}))
            .await
    }
    pub async fn audio(&self, path: &str, body: Value) -> Result<Vec<u8>> {
        let mut response = self
            .request(Method::POST, path)?
            .json(&body)
            .timeout(Duration::from_secs(18))
            .send()
            .await
            .map_err(|_| Error::Offline)?;
        let invalid = || Error::Message("语音数据异常，请稍后再试。".into());
        if !response.status().is_success() {
            decode(response, false).await?;
            return Err(invalid());
        }
        if response
            .headers()
            .get(header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            != Some("audio/wav")
        {
            return Err(invalid());
        }
        let mut buffer = Vec::new();
        while let Some(bytes) = response.chunk().await.map_err(|_| Error::Offline)? {
            if buffer.len() + bytes.len() > 1_048_576 {
                return Err(invalid());
            }
            buffer.extend_from_slice(&bytes);
        }
        Ok(buffer)
    }

    pub async fn send(
        &self,
        method: Method,
        path: String,
        body: Value,
        file: Option<PathBuf>,
    ) -> Result<Value> {
        let mut req = self.request(method, &path)?;
        if path == "/api/me/story-pat" {
            req = req.header("X-Story-Intent", "personal");
        }
        if let Some(file) = file {
            if tokio::fs::metadata(&file)
                .await
                .map_err(|_| Error::Message("无法读取附件".into()))?
                .len()
                > 64 * 1024 * 1024
            {
                return Err(Error::Message("附件超过 64 MB，请选择较小的文件。".into()));
            }
            let part = multipart::Part::file(file)
                .await
                .map_err(|_| Error::Message("无法打开附件".into()))?;
            let mut form = multipart::Form::new().part("file", part);
            if let Some(fields) = body.as_object() {
                for (k, v) in fields {
                    form = form.text(k.clone(), v.as_str().unwrap_or("").to_owned());
                }
            }
            req = req.multipart(form);
        } else if !body.is_null() {
            req = req.json(&body);
        }
        let response = req
            .timeout(Duration::from_secs(90))
            .send()
            .await
            .map_err(|_| {
                Error::Message("连接中断，提交结果未知。请刷新核对，未自动重试。".into())
            })?;
        decode(response, false).await
    }

    async fn resource(&self, source: &str) -> Result<Response> {
        let mut current = if source.starts_with("/api/") {
            Self::url(source)?
        } else {
            Url::parse(source).map_err(|_| Error::Message("无效的下载地址".into()))?
        };
        let mut internal = source.starts_with("/api/");
        for _ in 0..5 {
            let req = if internal {
                self.request(Method::GET, source)?
            } else {
                if current.scheme() != "https"
                    || !current.username().is_empty()
                    || current.password().is_some()
                {
                    return Err(Error::Message("下载地址须使用 HTTPS".into()));
                }
                self.client.get(current.clone())
            };
            let response = req.send().await.map_err(|_| Error::Offline)?;
            if response.status().is_success() {
                return Ok(response);
            }
            if internal && response.status().as_u16() == 401 {
                return Err(Error::Unauthorized);
            }
            if !response.status().is_redirection() {
                return Err(Error::Message(format!(
                    "下载失败 · HTTP {}",
                    response.status()
                )));
            }
            let next = response
                .headers()
                .get(header::LOCATION)
                .and_then(|h| h.to_str().ok())
                .and_then(|v| current.join(v).ok());
            current = next.ok_or_else(|| Error::Message("下载重定向无效".into()))?;
            // Even a same-site redirect receives no session. Object storage signs its own URLs.
            internal = false;
        }
        Err(Error::Message("下载重定向次数过多".into()))
    }
    pub async fn preview(&self, source: &str) -> Result<Vec<u8>> {
        let mut res = self.resource(source).await?;
        let mut bytes = Vec::new();
        while let Some(chunk) = res.chunk().await.map_err(|_| Error::Offline)? {
            if bytes.len() + chunk.len() > 16 * 1024 * 1024 {
                return Err(Error::Message("文件较大，请下载后查看".into()));
            }
            bytes.extend_from_slice(&chunk);
        }
        Ok(bytes)
    }

    pub async fn download(
        &self,
        source: String,
        path: PathBuf,
        progress: impl Fn(u64, Option<u64>),
    ) -> Result<PathBuf> {
        let dir = path
            .parent()
            .ok_or_else(|| Error::Message("无效的保存位置".into()))?;
        tokio::fs::create_dir_all(dir)
            .await
            .map_err(|_| Error::Message("无法打开默认下载目录，请检查桌面设置。".into()))?;
        let mut res = self.resource(&source).await?;
        let total = res.content_length();
        let tmp = tempfile::Builder::new()
            .prefix(".autodev-")
            .suffix(".part")
            .tempfile_in(dir)
            .map_err(|_| Error::Message("无法写入默认下载目录，请检查桌面设置。".into()))?;
        let (stream, part) = tmp.into_parts();
        let mut file = tokio::fs::File::from_std(stream);
        let mut written = 0u64;
        let mut next = std::time::Instant::now();
        while let Some(chunk) = res.chunk().await.map_err(|_| Error::Offline)? {
            file.write_all(&chunk)
                .await
                .map_err(|_| Error::Message("写入下载文件失败".into()))?;
            written += chunk.len() as u64;
            if next <= std::time::Instant::now() {
                progress(written, total);
                next = std::time::Instant::now() + Duration::from_millis(200);
            }
        }
        if total.is_some_and(|n| n != written) {
            return Err(Error::Message("文件下载不完整".into()));
        }
        file.flush()
            .await
            .map_err(|_| Error::Message("保存下载文件失败".into()))?;
        drop(file);
        let saved = persist_download(part, path)?;
        progress(written, Some(written));
        Ok(saved)
    }
}

// Reserve the final name atomically, including when two identical downloads finish together.
fn persist_download(mut part: tempfile::TempPath, path: PathBuf) -> Result<PathBuf> {
    let stem = path.file_stem().unwrap_or_default().to_string_lossy();
    let ext = path
        .extension()
        .map(|v| format!(".{}", v.to_string_lossy()))
        .unwrap_or_default();
    for n in 0..10000 {
        let dest = if n == 0 {
            path.clone()
        } else {
            path.with_file_name(format!("{stem} ({n}){ext}"))
        };
        match part.persist_noclobber(&dest) {
            Ok(()) => return Ok(dest),
            Err(e) if e.error.kind() == std::io::ErrorKind::AlreadyExists => part = e.path,
            Err(_) => return Err(Error::Message("无法保存文件，请检查默认下载目录。".into())),
        }
    }
    Err(Error::Message("同名文件过多，请整理默认下载目录。".into()))
}
async fn decode(r: Response, login: bool) -> Result<Value> {
    let status = r.status();
    if status.as_u16() == 401 && !login {
        return Err(Error::Unauthorized);
    }
    if status.as_u16() == 204 {
        return Ok(Value::Null);
    }
    let conflict = (status == reqwest::StatusCode::CONFLICT).then(|| r.url().path().to_owned());
    let v = r
        .json::<Value>()
        .await
        .map_err(|_| Error::Message(format!("服务暂不可用 · HTTP {status}")))?;
    if !status.is_success() {
        let reason = v["detail"]
            .as_str()
            .or_else(|| v["detail"][0]["msg"].as_str())
            .unwrap_or("操作未完成，请核对输入及当前权限");
        let message = reason.chars().take(200).collect();
        return Err(match conflict {
            Some(path) => Error::Conflict { path, message },
            None => Error::Message(message),
        });
    }
    Ok(v)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn duplicate_downloads_keep_existing_files_and_return_the_actual_path() {
        let dir = tempfile::tempdir().unwrap();
        let target = dir.path().join("交付.sql");
        for (n, name) in ["交付.sql", "交付 (1).sql", "交付 (2).sql"]
            .iter()
            .enumerate()
        {
            let part = tempfile::NamedTempFile::new_in(dir.path())
                .unwrap()
                .into_temp_path();
            std::fs::write(&part, [n as u8]).unwrap();
            assert_eq!(
                persist_download(part, target.clone()).unwrap(),
                dir.path().join(name)
            );
        }
        assert_eq!(std::fs::read(target).unwrap(), [0]);
    }
    #[test]
    fn authenticated_requests_are_confined_to_api() {
        for bad in [
            "//outside.example/api/",
            "https://outside.example/api/x",
            "/",
            "/api/../login",
            "/api/runner/claim",
            "/api/..\\x",
        ] {
            assert!(Api::url(bad).is_err());
        }
        assert!(Api::url("/api/requests/123").is_ok());
    }
}
#[cfg(all(test, not(feature = "local-fixture")))]
#[tokio::test]
#[ignore = "Read-only request to the public deployment"]
async fn public_https_is_reachable_from_native_transport() {
    let api = Api::new();
    let r = api.get("/api/desktop/pulse").await;
    assert!(
        matches!(r, Err(Error::Unauthorized)),
        "Public session endpoint must reject anonymous calls: {r:?}"
    );
}
