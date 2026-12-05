//! Synthetic-fixture tests for read-only Windows backup discovery.
//! Fixtures are generated in a fresh temp dir; no real Windows data is used.
use libbootforge::windows_backup::*;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

fn fresh_dir(tag: &str) -> PathBuf {
    let d = std::env::temp_dir().join(format!(
        "bootforge-wb-{tag}-{}-{}",
        std::process::id(),
        chrono::Utc::now().timestamp_nanos_opt().unwrap()
    ));
    fs::create_dir_all(&d).unwrap();
    d
}

fn put(path: &Path, bytes: &[u8]) {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, bytes).unwrap();
}

fn vhdx(len: usize) -> Vec<u8> {
    let mut v = vec![0u8; len];
    v[..8].copy_from_slice(b"vhdxfile");
    v
}

fn vhd_fixed(len: usize) -> Vec<u8> {
    let mut v = vec![0u8; len];
    let off = len - 512;
    v[off..off + 8].copy_from_slice(b"conectix");
    v
}

fn build_fixture(root: &Path) {
    let m = root.join("WindowsImageBackup/DESKTOP-TEST");
    put(&m.join("MediaId"), b"media");
    put(&m.join("Catalog/BackupGlobalCatalog"), b"cat");
    put(&m.join("Catalog/GlobalCatalog"), b"cat");
    let set = m.join("Backup 2026-11-30 101500");
    put(&set.join("aaaa-bbbb.vhdx"), &vhdx(4096));
    put(&set.join("BackupSpecs.xml"), b"<specs/>");
    // Broken image backup: no catalog, corrupt vhdx.
    let b = root.join("Old/WindowsImageBackup/BROKEN-PC/Backup 2025-01-02 030405");
    put(&b.join("disk.vhdx"), &[0u8; 64]);
    // File History, healthy + missing catalog.
    let fh = root.join("FileHistory/alice/DESKTOP-TEST");
    put(&fh.join("Configuration/Config1.xml"), b"<cfg/>");
    put(&fh.join("Configuration/Catalog1.edb"), b"edb");
    put(
        &fh.join("Data/C/Users/alice/doc (2026_11_30 10_15_00 UTC).txt"),
        b"hello",
    );
    let fh2 = root.join("FileHistory/bob/LAPTOP");
    put(&fh2.join("Configuration/Config1.xml"), b"<cfg/>");
    // Standalone disks.
    put(&root.join("images/sys.vhd"), &vhd_fixed(2048));
    put(&root.join("images/fake.vhdx"), b"not a vhdx at all");
    put(&root.join("images/notes.txt"), b"ignored");
}

fn hash_tree(root: &Path) -> BTreeMap<PathBuf, String> {
    let mut out = BTreeMap::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(d) = stack.pop() {
        for e in fs::read_dir(&d).unwrap().flatten() {
            let p = e.path();
            let m = fs::symlink_metadata(&p).unwrap();
            if m.is_dir() {
                stack.push(p);
            } else {
                let h = Sha256::digest(fs::read(&p).unwrap());
                out.insert(p, format!("{h:x}|{:?}", m.modified().unwrap()));
            }
        }
    }
    out
}

#[test]
fn discovers_all_backup_kinds_with_integrity() {
    let root = fresh_dir("all");
    build_fixture(&root);
    let r = discover_windows_backups(&root);
    assert!(r.read_only);
    assert!(r.errors.is_empty(), "{:?}", r.errors);

    let wib: Vec<_> = r
        .artifacts
        .iter()
        .filter(|a| a.kind == BackupKind::WindowsImageBackup)
        .collect();
    assert_eq!(wib.len(), 2);
    let good = wib
        .iter()
        .find(|a| a.machine.as_deref() == Some("DESKTOP-TEST"))
        .unwrap();
    assert_eq!(
        good.integrity,
        Integrity::StructurallyValid,
        "{:?}",
        good.findings
    );
    assert_eq!(
        good.backup_sets,
        vec!["Backup 2026-11-30 101500".to_string()]
    );
    assert_eq!(good.virtual_disks.len(), 1);
    assert!(good.virtual_disks[0].signature_valid);
    assert_eq!(good.virtual_disks[0].size_bytes, 4096);
    assert!(good.total_size_bytes >= 4096);
    assert!(good.newest_modified.is_some());

    let bad = wib
        .iter()
        .find(|a| a.machine.as_deref() == Some("BROKEN-PC"))
        .unwrap();
    assert_eq!(bad.integrity, Integrity::Suspect);
    assert!(bad.findings.iter().any(|f| f.contains("Catalog")));
    assert!(bad.findings.iter().any(|f| f.contains("signature")));

    let fh: Vec<_> = r
        .artifacts
        .iter()
        .filter(|a| a.kind == BackupKind::FileHistory)
        .collect();
    assert_eq!(fh.len(), 2);
    let alice = fh
        .iter()
        .find(|a| a.user.as_deref() == Some("alice"))
        .unwrap();
    assert_eq!(
        alice.integrity,
        Integrity::StructurallyValid,
        "{:?}",
        alice.findings
    );
    assert_eq!(alice.file_count, 3);
    let bob = fh
        .iter()
        .find(|a| a.user.as_deref() == Some("bob"))
        .unwrap();
    assert_eq!(bob.integrity, Integrity::Suspect);
    assert!(bob.findings.iter().any(|f| f.contains(".edb")));
    assert!(bob.findings.iter().any(|f| f.contains("Data")));

    let disks: Vec<_> = r
        .artifacts
        .iter()
        .filter(|a| a.kind == BackupKind::StandaloneVirtualDisk)
        .collect();
    assert_eq!(disks.len(), 2);
    let vhd = disks.iter().find(|a| a.path.ends_with("sys.vhd")).unwrap();
    assert_eq!(vhd.integrity, Integrity::StructurallyValid);
    assert_eq!(vhd.virtual_disks[0].format, DiskFormat::Vhd);
    let fake = disks
        .iter()
        .find(|a| a.path.ends_with("fake.vhdx"))
        .unwrap();
    assert_eq!(fake.integrity, Integrity::Suspect);
    fs::remove_dir_all(&root).unwrap();
}

#[test]
fn scan_is_read_only_bytes_and_mtimes_unchanged() {
    let root = fresh_dir("ro");
    build_fixture(&root);
    let before = hash_tree(&root);
    let _ = discover_windows_backups(&root);
    let after = hash_tree(&root);
    assert_eq!(before, after, "discovery mutated the fixture tree");
    fs::remove_dir_all(&root).unwrap();
}

#[test]
fn empty_volume_reports_nothing() {
    let root = fresh_dir("empty");
    put(&root.join("Users/x/readme.txt"), b"x");
    let r = discover_windows_backups(&root);
    assert!(r.artifacts.is_empty());
    assert!(r.errors.is_empty());
    fs::remove_dir_all(&root).unwrap();
}

#[test]
fn file_root_is_rejected() {
    let root = fresh_dir("file");
    let f = root.join("x.img");
    put(&f, b"x");
    let r = discover_windows_backups(&f);
    assert!(r.artifacts.is_empty());
    assert_eq!(r.errors.len(), 1);
    fs::remove_dir_all(&root).unwrap();
}

#[cfg(unix)]
#[test]
fn symlinks_are_not_followed() {
    let root = fresh_dir("link");
    let outside = fresh_dir("outside");
    put(&outside.join("escape.vhdx"), &vhdx(64));
    std::os::unix::fs::symlink(&outside, root.join("link")).unwrap();
    let r = discover_windows_backups(&root);
    assert!(r.artifacts.is_empty(), "{:?}", r.artifacts);
    fs::remove_dir_all(&root).unwrap();
    fs::remove_dir_all(&outside).unwrap();
}

#[test]
fn truncated_vhd_is_suspect() {
    let root = fresh_dir("trunc");
    put(&root.join("short.vhd"), &[0u8; 100]);
    let r = discover_windows_backups(&root);
    assert_eq!(r.artifacts.len(), 1);
    assert_eq!(r.artifacts[0].integrity, Integrity::Suspect);
    fs::remove_dir_all(&root).unwrap();
}
