use serde_json::{Value, json};
use std::{
    sync::mpsc::{Receiver, RecvTimeoutError},
    time::Duration,
};
use ureq::Agent;

#[derive(Clone)]
pub struct Monitor {
    url: String,
    fast: Agent,
    cloud: Agent,
}

fn agent(seconds: u64) -> Agent {
    Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .timeout_global(Some(Duration::from_secs(seconds)))
        .build()
        .into()
}

fn fields(data: &Value, keys: &[&str]) -> Value {
    Value::Object(
        keys.iter()
            .filter_map(|&k| data.get(k).map(|v| (k.to_owned(), v.clone())))
            .collect(),
    )
}

fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 128
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
}

fn response(
    result: Result<ureq::http::Response<ureq::Body>, ureq::Error>,
) -> Result<Value, String> {
    let mut response = result.map_err(|err| match err {
        ureq::Error::StatusCode(code) => format!("本机接口返回 {code}"),
        ureq::Error::Timeout(_) => "本机接口响应超时".into(),
        _ => "本机执行器未连接".into(),
    })?;
    if !response.status().is_success() {
        return Err("拒绝本机接口重定向".into());
    }
    response
        .body_mut()
        .with_config()
        .limit(16 * 1024 * 1024)
        .read_json()
        .map_err(|_| "本机接口响应异常或过大".into())
}

impl Monitor {
    pub fn new(port: u16) -> Self {
        Self {
            url: format!("http://127.0.0.1:{port}"),
            fast: agent(2),
            cloud: agent(12),
        }
    }

    pub fn health(&self) -> Result<Value, String> {
        let data = response(self.fast.get(format!("{}/healthz", self.url)).call())?;
        if data["status"] != "ok" || !data["runner_id"].is_string() || !data["pid"].is_u64() {
            return Err("本机端口未返回 AutoDev 状态".into());
        }
        let mut out = fields(
            &data,
            &[
                "runner_id",
                "state",
                "version",
                "active_count",
                "current_request_ids",
                "system_release_active_count",
                "workshop_active_count",
                "project_qa_active_count",
                "pid",
            ],
        );
        let usage = data
            .get("devcore_usage")
            .or_else(|| data.get("codex_usage"));
        if let Some(u) = usage.filter(|u| u["available"] == true) {
            out["remaining"] = u["primary"]["remaining_percent"].clone();
        }
        Ok(out)
    }

    pub fn tasks(&self) -> Result<Value, String> {
        let data = response(
            self.cloud
                .get(format!("{}/api/tasks?limit=80", self.url))
                .call(),
        )?;
        let list = data["tasks"].as_array().ok_or("任务列表格式无效")?;
        Ok(Value::Array(
            list.iter()
                .filter(|t| t["id"].as_str().is_some_and(valid_id))
                .map(|t| {
                    fields(
                        t,
                        &[
                            "id",
                            "work_item_id",
                            "title",
                            "project_name",
                            "task_type",
                            "status",
                            "current_activity",
                            "current_step",
                            "requester_name",
                            "updated_at",
                            "joint_project_count",
                            "joint_project_index",
                        ],
                    )
                })
                .collect(),
        ))
    }

    pub fn detail(&self, id: &str) -> Result<Value, String> {
        if !valid_id(id) {
            return Err("无效任务编号".into());
        }
        let data = response(
            self.cloud
                .get(format!("{}/api/tasks/{id}", self.url))
                .call(),
        )?;
        let task = &data["request"];
        if task["id"] != id {
            return Err("任务详情与当前任务不匹配".into());
        }
        // Raw runner responses include internal policies and repository configuration.
        let mut out = fields(
            task,
            &[
                "id",
                "branch_name",
                "created_at",
                "started_at",
                "completed_at",
                "result_summary",
                "error_message",
                "pr_url",
                "current_step",
                "status",
            ],
        );
        for (key, names) in [
            (
                "steps",
                &[
                    "step_code",
                    "name",
                    "status",
                    "message",
                    "duration_seconds",
                    "started_at",
                    "finished_at",
                ][..],
            ),
            ("events", &["created_at", "message"]),
            (
                "supplement_requests",
                &["question", "reason", "suggested_answer"],
            ),
        ] {
            out[key] = Value::Array(
                task[key]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .take(50)
                    .map(|item| fields(item, names))
                    .collect(),
            );
        }
        out["analysis_result"] = fields(
            &task["analysis_result"],
            &[
                "root_cause",
                "confidence",
                "is_data_issue",
                "code_change_needed",
                "evidence",
                "recommended_actions",
            ],
        );
        Ok(out)
    }

    fn start(&self, id: &str) -> Result<Watch, String> {
        if !valid_id(id) {
            return Err("无效任务编号".into());
        }
        let data = response(
            self.fast
                .post(format!("{}/api/watch/start", self.url))
                .send_json(json!({"request_id": id})),
        )?;
        let watcher = data["watcher_id"]
            .as_str()
            .filter(|s| valid_id(s))
            .ok_or("会话编号无效")?;
        Ok(Watch {
            task: id.to_owned(),
            watcher: watcher.to_owned(),
            cursor: data["cursor"].as_u64().unwrap_or(0),
        })
    }

    fn poll(&self, watch: &mut Watch) -> Result<Value, String> {
        let data = response(
            self.fast
                .get(format!(
                    "{}/api/watch/poll?request_id={}&watcher_id={}&after={}",
                    self.url, watch.task, watch.watcher, watch.cursor
                ))
                .call(),
        )?;
        let events = data["events"].as_array().ok_or("会话数据格式无效")?;
        watch.cursor = watch.cursor.max(data["cursor"].as_u64().unwrap_or(0));
        Ok(Value::Array(
            events
                .iter()
                .map(|e| fields(e, &["at", "kind", "group", "delta", "content"]))
                .collect(),
        ))
    }

    fn stop(&self, watch: &Watch) {
        let _ = self
            .fast
            .post(format!("{}/api/watch/stop", self.url))
            .send_json(json!({"request_id":watch.task,"watcher_id":watch.watcher}));
    }

    // One worker owns the watcher from start to stop, even if the UI switches
    // tasks or closes while a loopback call is in flight.
    pub fn stream(&self, commands: Receiver<Selection>, send: impl Fn(Value)) {
        let mut next = commands.recv().ok();
        while let Some(Selection::View { task, generation }) = next {
            let Some(id) = task else {
                next = commands.recv().ok();
                continue;
            };
            let mut watch = None;
            loop {
                let result = match &mut watch {
                    Some(w) => self.poll(w),
                    None => self.start(&id).map(|w| {
                        watch = Some(w);
                        json!([])
                    }),
                };
                let delay = match result {
                    Ok(events) => {
                        send(json!({"generation":generation,"events":events}));
                        Duration::from_millis(750)
                    }
                    Err(error) => {
                        send(json!({"generation":generation,"error":error}));
                        if let Some(w) = watch.take() {
                            self.stop(&w);
                        }
                        Duration::from_secs(3)
                    }
                };
                match commands.recv_timeout(delay) {
                    Err(RecvTimeoutError::Timeout) => continue,
                    cmd => {
                        next = cmd.ok();
                        break;
                    }
                }
            }
            if let Some(w) = watch {
                self.stop(&w);
            }
            if !matches!(next, Some(Selection::Quit)) {
                for cmd in commands.try_iter() {
                    next = Some(cmd);
                    if matches!(next, Some(Selection::Quit)) {
                        break;
                    }
                }
            }
        }
    }
}

pub enum Selection {
    View {
        task: Option<String>,
        generation: u64,
    },
    Quit,
}

struct Watch {
    task: String,
    watcher: String,
    cursor: u64,
}
