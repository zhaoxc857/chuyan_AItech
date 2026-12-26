fn main() {
    let attributes = tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&["cancel_startup", "save_json_file", "first_interactive"]),
    );
    tauri_build::try_build(attributes).expect("Tauri build failed");
}
