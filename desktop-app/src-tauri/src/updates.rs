use crate::BridgeState;
use sha2::{Digest, Sha256};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Mutex,
};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_updater::{Update, UpdaterExt};

#[derive(Default)]
struct Data {
    update: Option<Update>,
    bytes: Option<Vec<u8>>,
    downloading: bool,
}
#[derive(Default)]
pub struct Updates {
    data: Mutex<Data>,
    busy: AtomicBool,
    cancel: tokio::sync::Notify,
}
struct Busy<'a>(&'a AtomicBool);
impl Drop for Busy<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

#[tauri::command]
pub async fn app_update(
    app: AppHandle,
    request: serde_json::Value,
) -> Result<serde_json::Value, String> {
    let id = request["requestId"]
        .as_str()
        .filter(|s| !s.is_empty() && s.len() <= 128)
        .ok_or("request_id_invalid")?
        .to_owned();
    let command = request["command"].as_str().ok_or("command_invalid")?;
    let state = app.state::<Updates>();
    let result = if command == "cancel_update" {
        let data = state.data.lock().map_err(|_| "update_busy")?;
        if data.downloading {
            state.cancel.notify_one();
        }
        Ok(serde_json::json!({"status":if data.downloading {"cancelling"} else {"unchanged"}}))
    } else if state.busy.swap(true, Ordering::AcqRel) {
        Err("update_busy".into())
    } else {
        let _busy = Busy(&state.busy);
        match command {
            "check_update" => check(&app).await,
            "download_update" => download(&app).await,
            "discard_update" => discard(&app),
            "apply_update" => apply(&app, &id, request["params"]["packageId"].as_str()).await,
            _ => Err("command_invalid".into()),
        }
    };
    Ok(match result {
        Ok(data) => {
            serde_json::json!({"operationId":id,"requestId":id,"status":"confirmed","preview":false,"data":{"update":data}})
        }
        // These checks have definitively failed before downloading or installing.
        Err(code)
            if command == "check_update"
                && matches!(
                    code.as_str(),
                    "update_configuration_invalid"
                        | "update_feed_unavailable"
                        | "update_source_invalid"
                ) =>
        {
            serde_json::json!({"operationId":id,"requestId":id,"status":"confirmed","preview":false,
                "errorCode":code,"data":{"update":{"status":"failure"}}})
        }
        Err(code) => {
            serde_json::json!({"operationId":id,"requestId":id,"status":"unknown","preview":false,"errorCode":code})
        }
    })
}
pub fn valid_source(u: &Update) -> bool {
    u.download_url.scheme() == "https"
        && u.download_url.host_str() == Some("github.com")
        && u.download_url
            .path()
            .starts_with("/IIMovoMII/Codex-QQ/releases/download/app-v")
}
fn package_id(update: &Update) -> String {
    format!(
        "{}:{:x}",
        update.version,
        Sha256::digest(update.signature.as_bytes())
    )
}

fn discard(app: &AppHandle) -> Result<serde_json::Value, String> {
    let state = app.state::<Updates>();
    let mut data = state.data.lock().map_err(|_| "update_busy")?;
    data.bytes = None;
    Ok(serde_json::json!({"status":"available"}))
}

async fn check(app: &AppHandle) -> Result<serde_json::Value, String> {
    let mut update = app
        .updater_builder()
        .timeout(Duration::from_secs(20))
        .build()
        .map_err(|_| "update_configuration_invalid")?
        .check()
        .await
        .map_err(|_| "update_feed_unavailable")?;
    let state = app.state::<Updates>();
    let mut current = state.data.lock().map_err(|_| "update_busy")?;
    let data = if let Some(ref mut u) = update {
        if !valid_source(u) {
            return Err("update_source_invalid".into());
        }
        u.timeout = Some(Duration::from_secs(120));
        let keep = current
            .update
            .as_ref()
            .is_some_and(|old| old.version == u.version && old.signature == u.signature);
        if !keep {
            current.bytes = None;
        }
        serde_json::json!({"status":if current.bytes.is_some(){"verified"}else{"available"},"version":u.version,"packageId":package_id(u),"bytes":current.bytes.as_ref().map_or(0,Vec::len),"notes":u.body,"currentVersion":u.current_version})
    } else {
        current.bytes = None;
        serde_json::json!({"status":"latest","currentVersion":app.package_info().version.to_string()})
    };
    current.update = update;
    Ok(data)
}
async fn download(app: &AppHandle) -> Result<serde_json::Value, String> {
    const MAX_BYTES: usize = 200 * 1024 * 1024;
    let state = app.state::<Updates>();
    let update = {
        let mut value = state.data.lock().map_err(|_| "update_busy")?;
        let update = value.update.clone().ok_or("update_check_required")?;
        value.downloading = true;
        update
    };
    let mut received = 0usize;
    let mut oversized = false;
    let cancel = state.cancel.notified();
    tokio::pin!(cancel);
    cancel.as_mut().enable();
    let result = tokio::select! {
        result=update.download(|n,total| {
            received=received.saturating_add(n);
            if received>MAX_BYTES || total.is_some_and(|t|t>MAX_BYTES as u64) {
                oversized=true; state.cancel.notify_one();
            }
            let _=app.emit("update-progress",serde_json::json!({"received":received,"total":total}));
        },||{})=>result.map_err(|_|"update_download_or_signature_failed".to_owned()),
        _=&mut cancel=>Err("update_download_cancelled".to_owned()),
    };
    state.data.lock().map_err(|_| "update_busy")?.downloading = false;
    if oversized {
        return Err("update_package_too_large".into());
    }
    let bytes = result?;
    if bytes.len() > MAX_BYTES {
        return Err("update_package_too_large".into());
    }
    let size = bytes.len();
    state.data.lock().map_err(|_| "update_busy")?.bytes = Some(bytes);
    Ok(
        serde_json::json!({"status":"verified","version":update.version,"packageId":package_id(&update),"bytes":size}),
    )
}

#[derive(Debug, PartialEq)]
enum Preparation {
    Waiting(serde_json::Value),
    Prepared,
}

// Only an explicit, matching preparation permits consuming the download.
// A wait is a completed probe, never permission to start an installer.
fn preparation(reply: &serde_json::Value, id: &str, version: &str) -> Result<Preparation, String> {
    let update = &reply["data"]["update"];
    if reply["status"] == "confirmed" && reply["operationId"] == id && reply["preview"] == false {
        match update["status"].as_str() {
            Some("prepared") if update["version"] == version => return Ok(Preparation::Prepared),
            Some("waiting") if update["guard"]["allowed"] == false => {
                return Ok(Preparation::Waiting(update.clone()));
            }
            _ => {}
        }
    }
    Err("update_intent_not_confirmed".into())
}

fn install_after_shutdown(
    stopped: bool,
    data: &Mutex<Data>,
    install: impl FnOnce(Vec<u8>) -> bool,
) -> Result<(), String> {
    if !stopped {
        return Err("update_shutdown_not_confirmed".into());
    }
    let bytes = data
        .lock()
        .map_err(|_| "update_busy")?
        .bytes
        .take()
        .ok_or("verified_download_required")?;
    if !install(bytes) {
        return Err("update_install_not_confirmed".into());
    }
    Ok(())
}

async fn apply(
    app: &AppHandle,
    id: &str,
    expected: Option<&str>,
) -> Result<serde_json::Value, String> {
    let expected = expected.ok_or("verified_download_required")?.to_owned();
    let app2 = app.clone();
    let id = id.to_owned();
    tauri::async_runtime::spawn_blocking(move || {
        let state = app2.state::<BridgeState>();
        let mut bridge = state.0.lock().map_err(|_| "service_busy")?;
        let state = app2.state::<Updates>();
        let (update, digest) = {
            let value = state.data.lock().map_err(|_| "update_busy")?;
            let update = value.update.clone().ok_or("update_check_required")?;
            if package_id(&update) != expected {
                return Err("verified_download_required".into());
            }
            let bytes = value.bytes.as_ref().ok_or("verified_download_required")?;
            update
                .verify(bytes)
                .map_err(|_| "update_signature_failed")?;
            (update, format!("{:x}", Sha256::digest(bytes)))
        };
        // The bridge performs the final idle check after joining its listener.
        // The exclusive update operation keeps this verified download stable.
        let intent = bridge.request(serde_json::json!({
            "requestId":id, "command":"begin_update", "params":{
                "version":update.version, "sourceVersion":update.current_version,
                "sha256":digest, "confirmOnShutdown":true
            }
        }))?;
        if let Preparation::Waiting(waiting) = preparation(&intent, &id, &update.version)? {
            return Ok(waiting);
        }
        // The official updater re-verifies, starts NSIS and exits this process.
        let result =
            install_after_shutdown(bridge.shutdown_for_update(&id), &state.data, |bytes| {
                update.install(bytes).is_ok()
            });
        if let Err(error) = result {
            if bridge.exited() {
                *bridge = crate::bridge::ServiceBridge::spawn(&app2);
                let _ = bridge.request(
                    serde_json::json!({"command":"fail_update","params":{"operationId":id}}),
                );
            }
            return Err(error);
        }
        Ok(serde_json::json!({"status":"installing"}))
    })
    .await
    .map_err(|_| "update_task_not_confirmed".to_string())?
}

/// Offline release verification uses the pinned key and official verifier.
/// No window, worker, tray, singleton or user configuration is created.
pub fn verify_cli(
    package: &std::path::Path,
    metadata: &std::path::Path,
    compatibility: bool,
) -> Result<(), String> {
    let mut context = tauri::generate_context!();
    context.config_mut().app.windows.clear();
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .build(context)
        .map_err(|_| "verification_host_unavailable")?;
    let raw = std::fs::read(metadata).map_err(|_| "metadata_unavailable")?;
    if raw.len() > 128 * 1024 {
        return Err("metadata_too_large".into());
    }
    let raw = serde_json::from_slice(&raw).map_err(|_| "metadata_invalid")?;
    let mut builder = app.updater_builder();
    if !compatibility {
        builder = builder.version_comparator(|_, _| true);
    }
    let update = builder
        .build()
        .map_err(|_| "verification_configuration_invalid")?
        .restore_update(raw)
        .map_err(|_| "metadata_invalid")?
        .ok_or("version_not_newer")?;
    if !valid_source(&update) {
        return Err("update_source_invalid".into());
    }
    let bytes = std::fs::read(package).map_err(|_| "package_unavailable")?;
    update
        .verify(&bytes)
        .map_err(|_| "package_signature_or_signed_version_invalid".to_string())
}

#[cfg(test)]
mod tests {
    use super::{install_after_shutdown, preparation, Data, Mutex, Preparation};
    use serde_json::json;

    #[test]
    fn only_matching_preparation_can_consume_download() {
        let mut reply = json!({
            "status":"confirmed", "operationId":"attempt", "preview":false,
            "data":{"update":{"status":"prepared","version":"2.0.0"}}
        });
        assert_eq!(
            preparation(&reply, "attempt", "2.0.0"),
            Ok(Preparation::Prepared)
        );
        reply["preview"] = json!(true);
        assert!(preparation(&reply, "attempt", "2.0.0").is_err());
        reply["preview"] = json!(false);
        assert!(preparation(&reply, "old", "2.0.0").is_err());
        assert!(preparation(&reply, "attempt", "2.0.1").is_err());
        reply["status"] = json!("unknown");
        assert!(preparation(&reply, "attempt", "2.0.0").is_err());
        reply["status"] = json!("confirmed");
        for update in [
            json!({"status":"waiting","guard":{"allowed":true}}),
            json!({"status":"waiting"}),
            json!({"status":"installed","version":"2.0.0"}),
            json!({"status":"prepared"}),
            json!({}),
        ] {
            reply["data"]["update"] = update;
            assert!(preparation(&reply, "attempt", "2.0.0").is_err());
        }
    }

    #[test]
    fn late_notification_returns_a_wait_to_the_window() {
        let blocked = json!({"status":"waiting","guard":{
            "allowed":false,"reason":"delivery_pending","count":1
        }});
        let reply = json!({"status":"confirmed","operationId":"attempt","preview":false,"data":{"update":blocked}});
        assert_eq!(
            preparation(&reply, "attempt", "2.0.0"),
            Ok(Preparation::Waiting(blocked))
        );
    }

    #[test]
    fn failed_shutdown_keeps_package_and_does_not_invoke_installer() {
        let data = Mutex::new(Data {
            bytes: Some(vec![1, 2, 3]),
            ..Data::default()
        });
        assert!(install_after_shutdown(false, &data, |_| panic!("unexpected installer")).is_err());
        assert_eq!(data.lock().unwrap().bytes, Some(vec![1, 2, 3]));
        assert!(install_after_shutdown(true, &data, |bytes| bytes == [1, 2, 3]).is_ok());
        assert!(install_after_shutdown(true, &data, |_| panic!("second installer")).is_err());
    }
}
