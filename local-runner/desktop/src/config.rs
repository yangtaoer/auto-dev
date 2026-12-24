use serde_json::{Value, json};
use std::{
    collections::HashSet,
    env, fs,
    io::{Read, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
};

pub struct Config {
    pub root: PathBuf,
    pub runner: String,
    pub port: u16,
    pub configured: bool,
    log: PathBuf,
    presets: PathBuf,
}

impl Config {
    pub fn load() -> Result<Self, String> {
        let exe = env::current_exe().map_err(|e| e.to_string())?;
        let root = exe
            .ancestors()
            .find(|p| p.join("local-runner/desktop-control.ps1").is_file())
            .ok_or("请从 AutoDev 安装目录下的 local-runner\\bin 启动执行器。")?;
        let file = root.join("local-runner/.env.runner");
        let text = match fs::read_to_string(&file) {
            Ok(text) => text,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => String::new(),
            Err(_) => {
                return Err(
                    "无法读取 local-runner\\.env.runner，请检查文件权限和 UTF-8 编码。".into(),
                );
            }
        };
        Self::parse(root, &text, file.is_file())
    }

    // Read only the four non-secret settings needed by the desktop client.
    fn parse(root: &Path, text: &str, configured: bool) -> Result<Self, String> {
        let setting = |key: &str, fallback: &str| {
            env::var(key).ok().unwrap_or_else(|| {
                text.trim_start_matches('\u{feff}')
                    .lines()
                    .find_map(|line| {
                        let (k, v) = line.split_once('=')?;
                        (k.trim() == key)
                            .then(|| v.trim().trim_matches('"').trim_matches('\'').to_owned())
                    })
                    .unwrap_or_else(|| fallback.to_owned())
            })
        };
        let port = setting("AUTODEV_RUNNER_MONITOR_PORT", "28766")
            .parse::<u16>()
            .ok()
            .filter(|p| *p > 0)
            .ok_or("本机监控端口配置无效")?;
        Ok(Self {
            root: root.to_owned(),
            port,
            configured,
            runner: setting("AUTODEV_RUNNER_ID", "yangtao-pc"),
            log: root
                .join(setting("AUTODEV_DATA_DIR", "data"))
                .join("logs/runner.log"),
            presets: root.join(setting(
                "AUTODEV_PROJECT_PRESET_DIR",
                "local-runner/project-presets",
            )),
        })
    }

    pub fn logs(&self) -> Result<Value, String> {
        let mut file = match fs::File::open(&self.log) {
            Ok(f) => f,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                return Ok(json!("执行器日志尚未生成。"));
            }
            Err(_) => return Err("无法打开 runner.log，请检查日志目录权限。".into()),
        };
        const MAX: u64 = 512 * 1024;
        let size = file.metadata().map_err(|e| e.to_string())?.len();
        file.seek(SeekFrom::Start(size.saturating_sub(MAX)))
            .map_err(|e| e.to_string())?;
        let mut bytes = Vec::new();
        file.take(MAX)
            .read_to_end(&mut bytes)
            .map_err(|e| e.to_string())?;
        let text = String::from_utf8_lossy(&bytes);
        let mut lines: Vec<_> = text.lines().rev().take(700).collect();
        lines.reverse();
        Ok(json!(lines.join("\n")))
    }

    fn projects(&self) -> Result<Vec<(PathBuf, Value)>, String> {
        let mut projects = vec![];
        for entry in fs::read_dir(&self.presets).map_err(|_| "无法读取本机项目目录")? {
            let entry = entry.map_err(|e| e.to_string())?;
            let path = entry.path();
            if path.extension().is_none_or(|ext| ext != "json")
                || !entry.file_type().map_err(|e| e.to_string())?.is_file()
            {
                continue;
            }
            let text = fs::read_to_string(&path).map_err(|_| "无法读取项目预设")?;
            let project: Value = serde_json::from_str(text.trim_start_matches('\u{feff}'))
                .map_err(|_| format!("无法解析项目预设 {}", entry.file_name().to_string_lossy()))?;
            if project["project_key"]
                .as_str()
                .is_some_and(|s| !s.is_empty())
            {
                projects.push((path, project));
            }
        }
        projects.sort_by(|a, b| a.0.cmp(&b.0));
        Ok(projects)
    }

    pub fn aliases(&self) -> Result<Value, String> {
        Ok(Value::Array(self.projects()?.iter().map(|(_,p)| json!({
            "key": p["project_key"], "name": p["name"], "aliases": p["routing_title_keywords"]
        })).collect()))
    }

    pub fn save_aliases(
        &self,
        key: &str,
        previous: Vec<String>,
        aliases: Vec<String>,
    ) -> Result<Value, String> {
        let mut seen = HashSet::new();
        let normalized: Vec<_> = aliases
            .iter()
            .map(|s| s.trim())
            .filter(|s| !s.is_empty() && seen.insert(s.to_lowercase()))
            .collect();
        if normalized.is_empty() {
            return Err("请至少填写一个项目别名。".into());
        }
        let mut matches = self
            .projects()?
            .into_iter()
            .filter(|(_, p)| p["project_key"] == key);
        let (path, mut project) = matches
            .next()
            .ok_or("没有找到这个项目，请重新打开项目别名。")?;
        if matches.next().is_some() {
            return Err("项目键重复，无法确定应保存的文件。".into());
        }
        let current = &project["routing_title_keywords"];
        if *current != json!(previous) && !(current.is_null() && previous.is_empty()) {
            return Err("别名已被其他程序修改，请重新打开后编辑。".into());
        }
        project["routing_title_keywords"] = json!(normalized);
        let mut temp = tempfile::NamedTempFile::new_in(&self.presets).map_err(|e| e.to_string())?;
        writeln!(temp, "{project:#}").map_err(|e| e.to_string())?;
        temp.as_file().sync_all().map_err(|e| e.to_string())?;
        temp.persist(path)
            .map_err(|_| "无法保存项目预设，请检查写入权限。")?;
        Ok(json!(normalized))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(root: &Path) -> Config {
        Config {
            root: root.to_owned(),
            runner: "test".into(),
            configured: true,
            port: 28766,
            log: root.join("runner.log"),
            presets: root.to_owned(),
        }
    }

    #[test]
    fn save_only_the_selected_aliases_and_detect_stale_edits() {
        let dir = tempfile::tempdir().unwrap();
        let config = fixture(dir.path());
        let preset = dir.path().join("project.json");
        let original =
            json!({"project_key":"demo","routing_title_keywords":["old"],"private":{"v":5}});
        fs::write(&preset, format!("\u{feff}{original}")).unwrap();
        let public = config.aliases().unwrap();
        assert_eq!(public[0]["key"], "demo");
        assert!(public[0].get("private").is_none());
        for (key, alias) in [("../project", "anything"), ("demo", "   ")] {
            assert!(
                config
                    .save_aliases(key, vec!["old".into()], vec![alias.into()])
                    .is_err()
            );
        }
        let updated = config
            .save_aliases(
                "demo",
                vec!["old".into()],
                vec!["Demo ".into(), " demo".into(), " 例子".into()],
            )
            .unwrap();
        assert_eq!(updated, json!(["Demo", "例子"]));
        assert!(
            config
                .save_aliases("demo", vec!["old".into()], vec!["stale".into()])
                .is_err()
        );
        let current: Value = serde_json::from_slice(&fs::read(preset).unwrap()).unwrap();
        assert_eq!(current["private"], original["private"]);
        assert_eq!(current["routing_title_keywords"], updated);
    }

    #[test]
    fn log_tail_survives_missing_file_and_large_utf8_output() {
        let dir = tempfile::tempdir().unwrap();
        let config = fixture(dir.path());
        assert_eq!(config.logs().unwrap(), "执行器日志尚未生成。");
        let log = "测试".repeat(100000) + "\n" + &"line\n".repeat(750) + "结尾";
        fs::write(&config.log, log).unwrap();
        let tail = config.logs().unwrap();
        let tail = tail.as_str().unwrap();
        assert_eq!(tail.lines().count(), 700);
        assert!(tail.starts_with("line\n") && tail.ends_with("结尾"));
    }
}
