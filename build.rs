fn main() {
    println!("cargo:rerun-if-changed=assets/icon.ico");
    slint_build::compile_with_config(
        "ui/app.slint",
        slint_build::CompilerConfiguration::new().with_style("fluent-light".into()),
    )
    .expect("compile ShutStart UI");
    let mut resource = winresource::WindowsResource::new();
    resource
        .set_icon("assets/icon.ico")
        .set("ProductName", "ShutStart")
        .set("FileDescription", "ShutStart 开机启动管理器")
        .set("OriginalFilename", "ShutStart.exe");
    resource
        .compile()
        .expect("embed Windows application resources");
}
