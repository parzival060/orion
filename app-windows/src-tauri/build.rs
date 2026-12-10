fn main() {
    // `mensaje` es el único comando: la página del servidor local (origen remoto para Tauri) lo puede llamar
    // gracias a capabilities/pagina.json
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(tauri_build::AppManifest::new().commands(&["mensaje"])),
    )
    .expect("tauri-build falló");
}
