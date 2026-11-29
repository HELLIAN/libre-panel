//! FreeType for the browser: the archive tools/web_panel.py made of its sources
//! (LP_WEB_FREETYPE names its folder), linked into the program. Without it the crate can
//! still be checked (cargo check, cargo clippy: what CI does); only a build needs it.
fn main() {
    println!("cargo:rerun-if-env-changed=LP_WEB_FREETYPE");
    match std::env::var("LP_WEB_FREETYPE") {
        Ok(folder) => {
            println!("cargo:rustc-link-search=native={folder}");
            println!("cargo:rustc-link-lib=static=freetype");
        }
        Err(_) => println!(
            "cargo:warning=LP_WEB_FREETYPE is not set: the program will not link (tools/web_panel.py builds it)"
        ),
    }
}
