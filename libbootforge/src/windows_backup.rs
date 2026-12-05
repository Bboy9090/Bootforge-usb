//! Read-only discovery of Windows backup artifacts on a mounted volume or an
//! extracted image tree.
//!
//! Detects:
//! * `WindowsImageBackup/<Machine>/Backup YYYY-MM-DD HHMMSS/` system-image sets
//! * File History stores (`<root>/FileHistory/<User>/<Machine>/Configuration/Config*.xml`)
//! * Stand-alone `.vhdx` / `.vhd` disk images
//!
//! Safety contract: this module only calls `read_dir`, `symlink_metadata` and
//! `File::open` (read-only). It never creates, writes, renames or deletes, and it
//! never follows symbolic links. Integrity is limited to *structural* checks
//! (container signatures, expected companion files); it does NOT validate
//! VHDX log/BAT/region checksums or the File History ESE catalog.
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

/// Maximum directory depth searched below the scan root.
pub const DEFAULT_MAX_DEPTH: usize = 8;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum BackupKind {
    WindowsImageBackup,
    FileHistory,
    StandaloneVirtualDisk,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum DiskFormat {
    Vhdx,
    Vhd,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Integrity {
    /// All structural checks passed.
    StructurallyValid,
    /// Some expected parts are missing or a container signature is wrong.
    Suspect,
    /// The artifact could not be read.
    Unreadable,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct VirtualDiskInfo {
    pub path: PathBuf,
    pub format: DiskFormat,
    pub size_bytes: u64,
    pub modified: Option<DateTime<Utc>>,
    pub signature_valid: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BackupArtifact {
    pub kind: BackupKind,
    pub path: PathBuf,
    /// Machine name (image backups, File History) when derivable from the layout.
    pub machine: Option<String>,
    /// User name (File History only).
    pub user: Option<String>,
    pub total_size_bytes: u64,
    pub file_count: u64,
    pub newest_modified: Option<DateTime<Utc>>,
    /// Backup set folder names, e.g. `Backup 2026-11-30 101500`.
    pub backup_sets: Vec<String>,
    pub virtual_disks: Vec<VirtualDiskInfo>,
    pub integrity: Integrity,
    pub findings: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiscoveryReport {
    pub root: PathBuf,
    pub scanned_at: DateTime<Utc>,
    pub read_only: bool,
    pub artifacts: Vec<BackupArtifact>,
    pub errors: Vec<String>,
}

fn mtime(meta: &fs::Metadata) -> Option<DateTime<Utc>> {
    meta.modified().ok().map(DateTime::<Utc>::from)
}

fn disk_format(path: &Path) -> Option<DiskFormat> {
    match path.extension()?.to_str()?.to_ascii_lowercase().as_str() {
        "vhdx" => Some(DiskFormat::Vhdx),
        "vhd" => Some(DiskFormat::Vhd),
        _ => None,
    }
}

/// Structural signature check, read-only.
/// VHDX: file type identifier `vhdxfile` at offset 0.
/// VHD: footer cookie `conectix` in the last 512 bytes (fixed) or at offset 0
/// (copy of footer in dynamic/differencing disks).
pub fn check_disk_signature(path: &Path, format: DiskFormat) -> std::io::Result<bool> {
    let mut f = File::open(path)?;
    let len = f.metadata()?.len();
    let mut buf = [0u8; 8];
    match format {
        DiskFormat::Vhdx => {
            if len < 8 {
                return Ok(false);
            }
            f.read_exact(&mut buf)?;
            Ok(&buf == b"vhdxfile")
        }
        DiskFormat::Vhd => {
            if len < 512 {
                return Ok(false);
            }
            f.read_exact(&mut buf)?;
            if &buf == b"conectix" {
                return Ok(true);
            }
            f.seek(SeekFrom::Start(len - 512))?;
            f.read_exact(&mut buf)?;
            Ok(&buf == b"conectix")
        }
    }
}

fn inspect_disk(path: &Path, meta: &fs::Metadata, format: DiskFormat) -> VirtualDiskInfo {
    VirtualDiskInfo {
        path: path.to_path_buf(),
        format,
        size_bytes: meta.len(),
        modified: mtime(meta),
        signature_valid: check_disk_signature(path, format).unwrap_or(false),
    }
}

#[derive(Default)]
struct TreeStats {
    size: u64,
    files: u64,
    newest: Option<DateTime<Utc>>,
    disks: Vec<VirtualDiskInfo>,
    names: Vec<String>,
}

/// Walk a subtree (no symlink following) collecting sizes, dates and disks.
fn tree_stats(dir: &Path, depth: usize, errors: &mut Vec<String>) -> TreeStats {
    let mut st = TreeStats::default();
    walk(dir, depth, &mut st, errors);
    st
}

fn walk(dir: &Path, depth: usize, st: &mut TreeStats, errors: &mut Vec<String>) {
    let entries = match fs::read_dir(dir) {
        Ok(e) => e,
        Err(e) => {
            errors.push(format!("{}: {e}", dir.display()));
            return;
        }
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() {
            continue;
        }
        if meta.is_dir() {
            if depth > 0 {
                walk(&path, depth - 1, st, errors);
            }
            continue;
        }
        if !meta.is_file() {
            continue;
        }
        st.files += 1;
        st.size = st.size.saturating_add(meta.len());
        if let Some(t) = mtime(&meta) {
            st.newest = Some(st.newest.map_or(t, |n| n.max(t)));
        }
        if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
            st.names.push(name.to_string());
        }
        if let Some(fmt) = disk_format(&path) {
            st.disks.push(inspect_disk(&path, &meta, fmt));
        }
    }
}

fn subdirs(dir: &Path) -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = fs::read_dir(dir)
        .map(|rd| {
            rd.flatten()
                .map(|e| e.path())
                .filter(|p| fs::symlink_metadata(p).map(|m| m.is_dir()).unwrap_or(false))
                .collect()
        })
        .unwrap_or_default();
    out.sort();
    out
}

fn name_of(p: &Path) -> String {
    p.file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default()
}

fn is_backup_set_name(name: &str) -> bool {
    // "Backup YYYY-MM-DD HHMMSS"
    let Some(rest) = name.strip_prefix("Backup ") else {
        return false;
    };
    let b = rest.as_bytes();
    b.len() == 17
        && b[4] == b'-'
        && b[7] == b'-'
        && b[10] == b' '
        && b.iter()
            .enumerate()
            .all(|(i, c)| matches!(i, 4 | 7 | 10) || c.is_ascii_digit())
}

fn inspect_image_backup(wib: &Path, errors: &mut Vec<String>) -> Vec<BackupArtifact> {
    let mut out = Vec::new();
    for machine_dir in subdirs(wib) {
        let mut findings = Vec::new();
        let st = tree_stats(&machine_dir, 4, errors);
        let backup_sets: Vec<String> = subdirs(&machine_dir)
            .iter()
            .map(|p| name_of(p))
            .filter(|n| is_backup_set_name(n))
            .collect();
        let has_catalog = machine_dir.join("Catalog").is_dir();
        let has_media_id = machine_dir.join("MediaId").is_file();
        if backup_sets.is_empty() {
            findings.push("No 'Backup YYYY-MM-DD HHMMSS' set folder found".into());
        }
        if !has_catalog {
            findings.push("Catalog folder missing".into());
        }
        if !has_media_id {
            findings.push("MediaId file missing".into());
        }
        if st.disks.is_empty() {
            findings.push("No .vhdx/.vhd system image found".into());
        }
        let bad: Vec<_> = st.disks.iter().filter(|d| !d.signature_valid).collect();
        for d in &bad {
            findings.push(format!(
                "Invalid {:?} signature: {}",
                d.format,
                d.path.display()
            ));
        }
        let integrity = if findings.is_empty() {
            Integrity::StructurallyValid
        } else {
            Integrity::Suspect
        };
        out.push(BackupArtifact {
            kind: BackupKind::WindowsImageBackup,
            path: machine_dir.clone(),
            machine: Some(name_of(&machine_dir)),
            user: None,
            total_size_bytes: st.size,
            file_count: st.files,
            newest_modified: st.newest,
            backup_sets,
            virtual_disks: st.disks,
            integrity,
            findings,
        });
    }
    if out.is_empty() {
        out.push(BackupArtifact {
            kind: BackupKind::WindowsImageBackup,
            path: wib.to_path_buf(),
            machine: None,
            user: None,
            total_size_bytes: 0,
            file_count: 0,
            newest_modified: None,
            backup_sets: vec![],
            virtual_disks: vec![],
            integrity: Integrity::Suspect,
            findings: vec!["WindowsImageBackup folder contains no machine folder".into()],
        });
    }
    out
}

fn inspect_file_history(fh: &Path, errors: &mut Vec<String>) -> Vec<BackupArtifact> {
    let mut out = Vec::new();
    for user_dir in subdirs(fh) {
        for machine_dir in subdirs(&user_dir) {
            let cfg = machine_dir.join("Configuration");
            let data = machine_dir.join("Data");
            if !cfg.is_dir() && !data.is_dir() {
                continue;
            }
            let mut findings = Vec::new();
            let cfg_stats = tree_stats(&cfg, 1, &mut Vec::new());
            let has_config_xml = cfg_stats.names.iter().any(|n| {
                let l = n.to_ascii_lowercase();
                l.starts_with("config") && l.ends_with(".xml")
            });
            let has_catalog = cfg_stats
                .names
                .iter()
                .any(|n| n.to_ascii_lowercase().ends_with(".edb"));
            if !cfg.is_dir() {
                findings.push("Configuration folder missing".into());
            } else {
                if !has_config_xml {
                    findings.push("No Config*.xml in Configuration".into());
                }
                if !has_catalog {
                    findings.push("No Catalog*.edb in Configuration".into());
                }
            }
            if !data.is_dir() {
                findings.push("Data folder missing (no file versions stored)".into());
            }
            let st = tree_stats(&machine_dir, DEFAULT_MAX_DEPTH, errors);
            out.push(BackupArtifact {
                kind: BackupKind::FileHistory,
                path: machine_dir.clone(),
                machine: Some(name_of(&machine_dir)),
                user: Some(name_of(&user_dir)),
                total_size_bytes: st.size,
                file_count: st.files,
                newest_modified: st.newest,
                backup_sets: vec![],
                virtual_disks: vec![],
                integrity: if findings.is_empty() {
                    Integrity::StructurallyValid
                } else {
                    Integrity::Suspect
                },
                findings,
            });
        }
    }
    out
}

fn discover_inner(dir: &Path, depth: usize, report: &mut DiscoveryReport) {
    let entries = match fs::read_dir(dir) {
        Ok(e) => e,
        Err(e) => {
            report.errors.push(format!("{}: {e}", dir.display()));
            return;
        }
    };
    let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
    paths.sort();
    for path in paths {
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() {
            continue;
        }
        let name = name_of(&path);
        if meta.is_dir() {
            if name.eq_ignore_ascii_case("WindowsImageBackup") {
                let arts = inspect_image_backup(&path, &mut report.errors);
                report.artifacts.extend(arts);
                continue;
            }
            if name.eq_ignore_ascii_case("FileHistory") {
                let arts = inspect_file_history(&path, &mut report.errors);
                if !arts.is_empty() {
                    report.artifacts.extend(arts);
                    continue;
                }
            }
            if depth > 0 {
                discover_inner(&path, depth - 1, report);
            }
        } else if meta.is_file() {
            if let Some(fmt) = disk_format(&path) {
                let disk = inspect_disk(&path, &meta, fmt);
                let mut findings = Vec::new();
                if !disk.signature_valid {
                    findings.push(format!("Invalid {fmt:?} signature"));
                }
                report.artifacts.push(BackupArtifact {
                    kind: BackupKind::StandaloneVirtualDisk,
                    path: path.clone(),
                    machine: None,
                    user: None,
                    total_size_bytes: disk.size_bytes,
                    file_count: 1,
                    newest_modified: disk.modified,
                    backup_sets: vec![],
                    integrity: if disk.signature_valid {
                        Integrity::StructurallyValid
                    } else {
                        Integrity::Suspect
                    },
                    virtual_disks: vec![disk],
                    findings,
                });
            }
        }
    }
}

/// Scan `root` (a mounted volume or an extracted image directory) read-only.
pub fn discover_windows_backups(root: &Path) -> DiscoveryReport {
    discover_windows_backups_with_depth(root, DEFAULT_MAX_DEPTH)
}

pub fn discover_windows_backups_with_depth(root: &Path, max_depth: usize) -> DiscoveryReport {
    let mut report = DiscoveryReport {
        root: root.to_path_buf(),
        scanned_at: Utc::now(),
        read_only: true,
        artifacts: Vec::new(),
        errors: Vec::new(),
    };
    match fs::symlink_metadata(root) {
        Ok(m) if m.is_dir() => {}
        Ok(_) => {
            report
                .errors
                .push(format!("{} is not a directory", root.display()));
            return report;
        }
        Err(e) => {
            report.errors.push(format!("{}: {e}", root.display()));
            return report;
        }
    }
    discover_inner(root, max_depth, &mut report);
    report
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backup_set_name_parser() {
        assert!(is_backup_set_name("Backup 2026-11-30 101500"));
        assert!(!is_backup_set_name("Backup 2026-11-30"));
        assert!(!is_backup_set_name("Backup 2026/11/30 101500"));
        assert!(!is_backup_set_name("Catalog"));
    }

    #[test]
    fn missing_root_reports_error_not_panic() {
        let r = discover_windows_backups(Path::new("/nonexistent/bootforge-wb-test"));
        assert!(r.artifacts.is_empty());
        assert_eq!(r.errors.len(), 1);
        assert!(r.read_only);
    }
}
