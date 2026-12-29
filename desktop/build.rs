use std::{env, fs, path::PathBuf, process::Command};

fn main() {
    slint_build::compile_with_config(
        "ui/workspace.slint",
        slint_build::CompilerConfiguration::new()
            .with_style("fluent-light".into())
            .embed_resources(slint_build::EmbedResourcesKind::EmbedFiles),
    )
    .unwrap();
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let icon = "../app/static/citrus/desktop.ico";
    println!("cargo:rerun-if-changed={icon}");
    println!("cargo:rerun-if-changed=../VERSION");
    let version = include_str!("../VERSION").trim();
    let (base, build) = version.split_once("-Beta.").unwrap();
    assert_eq!(format!("{base}.0-beta.{build}"), env!("CARGO_PKG_VERSION"));
    let fields = format!("{},0,{build}", base.replace('.', ","));
    let rc = out.join("app.rc");
    fs::write(
        &rc,
        format!(
            r#"
1 ICON "{icon}"
1 VERSIONINFO
FILEVERSION {fields}
PRODUCTVERSION {fields}
FILEOS 0x40004
FILETYPE 1
BEGIN
    BLOCK "StringFileInfo"
    BEGIN
        BLOCK "040904B0"
        BEGIN
            VALUE "FileDescription", "AutoDev Workspace"
            VALUE "ProductName", "AutoDev"
            VALUE "FileVersion", "{version}"
            VALUE "ProductVersion", "{version}"
        END
    END
    BLOCK "VarFileInfo"
    BEGIN
        VALUE "Translation", 0x409, 1200
    END
END
"#
        ),
    )
    .unwrap();
    let msvc = env::var("CARGO_CFG_TARGET_ENV").unwrap() == "msvc";
    let obj = out.join(if msvc { "app.res" } else { "app.o" });
    let mut compiler = if msvc {
        let mut c = Command::new("rc.exe");
        c.arg("/fo").arg(&obj).arg(&rc);
        c
    } else {
        let mut c = Command::new("windres.exe");
        if let Ok(pp) = env::var("WINDRES_PREPROCESSOR") {
            c.arg(format!("--preprocessor={pp}"));
        }
        c.args(["-O", "coff", "-i"]).arg(&rc).arg("-o").arg(&obj);
        c
    };
    assert!(
        compiler
            .status()
            .expect("Windows resource compiler")
            .success()
    );
    println!("cargo:rustc-link-arg={}", obj.display());
}
