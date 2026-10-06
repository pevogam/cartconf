use std::io::Write;
use std::process::Command;

#[test]
fn dictionary_overrides_follow_file_and_string_inputs() {
    let mut config = tempfile::NamedTempFile::new().unwrap();
    writeln!(config, "value = 0\nkept = yes").unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_cartconf"))
        .args([
            "--repr",
            "--dict",
            "value=${value}2",
            "--dict",
            "reference=${value}",
            "--dict",
            "value=${value}3",
            "--dict",
            "equals=a=b",
            "--dict",
            "empty=",
            "--dict",
            "quoted='hello world'",
        ])
        .arg(config.path())
        .args(["--", "value += 1"])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let stdout = String::from_utf8(output.stdout).unwrap();
    for assignment in [
        "\"value\": \"0123\"",
        "\"reference\": \"012\"",
        "\"kept\": \"yes\"",
        "\"equals\": \"a=b\"",
        "\"empty\": \"\"",
        "\"quoted\": \"hello world\"",
    ] {
        assert!(stdout.contains(assignment), "{stdout}");
    }
}

#[test]
fn malformed_dictionary_assignments_are_rejected() {
    for assignment in ["missing_equals", "=missing_key", " =blank_key"] {
        let output = Command::new(env!("CARGO_BIN_EXE_cartconf"))
            .args(["--dict", assignment, "unused.cfg"])
            .output()
            .unwrap();
        assert!(!output.status.success());
        assert!(String::from_utf8_lossy(&output.stderr).contains("expected KEY=VALUE"));
    }
}

#[test]
fn dictionary_syntax_errors_are_reported() {
    let mut config = tempfile::NamedTempFile::new().unwrap();
    writeln!(config, "value = original").unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_cartconf"))
        .args(["--dict", "value=changed\nbroken ?! value"])
        .arg(config.path())
        .output()
        .unwrap();
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("Error:"));
}
