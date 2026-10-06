//! Main entry point for the cartconf binary.
//! This provides a command-line interface to parse configuration files
//! similar to the parse entry point in Python (parse script).

use std::io::{self, BufWriter, Write};
use std::rc::Rc;

use clap::{Arg, ArgAction, Command};
use hashbrown::HashMap;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use cartconf::{parse_dict, parse_str, parse_file, Node, PreDict};
use cartconf::{ParamKey, ParamKeyHashMapExt, ParamVal};

/// Print a dictionary in the default mode
fn print_dict_default(
    out: &mut impl Write,
    count: usize,
    fullname: bool,
    contents: bool,
    d: &HashMap<ParamKey, ParamVal>,
) -> io::Result<()> {
    write!(out, "dict {:4}:  ", count + 1)?;
    if let Some(name) = d.get_str(if fullname { "name" } else { "shortname" }) {
        write!(out, "{}", name)?;
    }
    writeln!(out)?;

    if contents {
        let mut keys: Vec<&ParamKey> = d.keys().collect();
        keys.sort_by_cached_key(|a| a.to_string());
        for key in keys {
            if let Some(value) = d.get(key) {
                writeln!(out, "    {} = {}", key, value)?;
            }
        }
    }
    Ok(())
}

fn py_quote_string(value: &str) -> String {
    let escaped = value
        .replace('\\', "\\\\")
        .replace('\n', "\\n")
        .replace('"', "\\\"");
    format!("\"{}\"", escaped)
}

fn py_repr_key(key: &ParamKey) -> String {
    match key {
        ParamKey::String(s) => py_quote_string(s),
        ParamKey::Tuple(parts) => {
            let items: Vec<String> = parts.iter().map(|part| py_quote_string(part)).collect();
            format!("({})", items.join(", "))
        }
    }
}

fn py_repr_val(value: &ParamVal) -> String {
    match value {
        ParamVal::String(s) => py_quote_string(s),
        ParamVal::List(items) => {
            let items: Vec<String> = items.iter().map(|item| py_quote_string(item)).collect();
            format!("[{}]", items.join(", "))
        }
        ParamVal::Dict(map) => {
            let mut parts: Vec<String> = map
                .iter()
                .map(|(k, v)| format!("{}: {}", py_quote_string(k), py_quote_string(v)))
                .collect();
            parts.sort();
            format!("{{{}}}", parts.join(", "))
        }
    }
}

/// Print a dictionary in repr mode (Python format)
fn print_dict_repr(out: &mut impl Write, d: &HashMap<ParamKey, ParamVal>) -> io::Result<()> {
    let mut items: Vec<String> = d
        .iter()
        .map(|(k, v)| format!("{}: {}", py_repr_key(k), py_repr_val(v)))
        .collect();
    items.sort();
    writeln!(out, "    {{{}}},", items.join(", "))
}

fn parse_assignment(value: &str) -> Result<(String, String), String> {
    match value.split_once('=') {
        Some((key, value)) if !key.trim().is_empty() => {
            Ok((key.trim().to_string(), value.to_string()))
        }
        _ => Err("expected KEY=VALUE with a nonempty key".to_string()),
    }
}

fn main() {
    let matches = Command::new("cartconf")
        .version(env!("CARGO_PKG_VERSION"))
        .author("Cartconf Team")
        .about("Parse configuration files and output dictionaries")
        .override_usage(
            "usage: cartconf [options] filename [extra code] ...\n\nExample:\n\n    cartconf tests.cfg \"only my_set\" \"no qcow2\"",
        )
        .arg(
            Arg::new("filename")
                .help("Configuration file to parse")
                .required(true)
                .index(1),
        )
        .arg(
            Arg::new("extra")
                .help("Extra code to parse after the file")
                .num_args(1..)
                .last(true)
                .index(2),
        )
        .arg(
            Arg::new("extra_dicts")
                .short('D')
                .long("dict")
                .help("Dictionary assignment to parse after all extra code (repeatable)")
                .value_name("KEY=VALUE")
                .value_parser(parse_assignment)
                .action(ArgAction::Append),
        )
        .arg(
            Arg::new("verbose")
                .short('v')
                .long("verbose")
                .help("include debug messages in console output")
                .action(ArgAction::SetTrue),
        )
        .arg(
            Arg::new("fullname")
                .short('f')
                .long("fullname")
                .help("show full dict names instead of short names")
                .action(ArgAction::SetTrue),
        )
        .arg(
            Arg::new("contents")
                .short('c')
                .long("contents")
                .help("show dict contents")
                .action(ArgAction::SetTrue),
        )
        .arg(
            Arg::new("repr")
                .short('r')
                .long("repr")
                .help("output parsing results Python format")
                .action(ArgAction::SetTrue),
        )
        .arg(
            Arg::new("defaults")
                .short('d')
                .long("defaults")
                .help("use only default variant of variants if there is some")
                .action(ArgAction::SetTrue),
        )
        .arg(
            Arg::new("expand")
                .short('e')
                .long("expand")
                .help("list of variants which should be expanded when defaults is enabled. \"name, name, name\"")
                .value_name("EXPAND")
                .num_args(1),
        )
        .arg(
            Arg::new("skip-dups")
                .short('s')
                .long("skip-dups")
                .help("Don't drop variables with different suffixes and same val")
                .action(ArgAction::SetFalse),
        )
        .get_matches();

    let verbose = matches.get_flag("verbose");
    let fullname = matches.get_flag("fullname");
    let contents = matches.get_flag("contents");
    let repr_mode = matches.get_flag("repr");
    let defaults = matches.get_flag("defaults");
    let skipdups = matches.get_flag("skip-dups");

    let expand: Vec<String> = if let Some(expand_str) = matches.get_one::<String>("expand") {
        expand_str.split(',').map(|s| s.trim().to_string()).collect()
    } else {
        Vec::new()
    };

    let filename = matches.get_one::<String>("filename").unwrap();
    let extra_strings: Vec<String> = if let Some(vals) = matches.get_many::<String>("extra") {
        vals.cloned().collect()
    } else {
        Vec::new()
    };
    let extra_dicts: Vec<(String, String)> = matches
        .get_many::<(String, String)>("extra_dicts")
        .map(|values| values.cloned().collect())
        .unwrap_or_default();

    if let Err(err) = run_parser(
        filename,
        &extra_strings,
        &extra_dicts,
        defaults,
        &expand,
        verbose,
        skipdups,
        fullname,
        contents,
        repr_mode,
    ) {
        eprintln!("Error: {}", err);
        std::process::exit(1);
    }
}

#[allow(clippy::too_many_arguments)]
fn run_parser(
    filename: &str,
    extra_strings: &[String],
    extra_dicts: &[(String, String)],
    defaults: bool,
    expand_defaults: &[String],
    debug: bool,
    skipdups: bool,
    fullname: bool,
    contents: bool,
    repr_mode: bool,
) -> Result<(), String> {
    pyo3::Python::initialize();
    let mut node = Node::default();
    let expand_defaults = if expand_defaults.is_empty() {
        None
    } else {
        Some(expand_defaults.to_vec())
    };

    node = parse_file(
        filename.to_string(),
        node,
        None,
        defaults,
        expand_defaults.clone(),
    )
    .map_err(|e| e.to_string())?;

    for extra in extra_strings {
        node = parse_str(
            extra.clone(),
            node,
            None,
            defaults,
            expand_defaults.clone(),
        )
        .map_err(|e| e.to_string())?;
    }

    node = Python::attach(|py| -> PyResult<Node> {
        for (key, value) in extra_dicts {
            let cfgdict = PyDict::new(py);
            cfgdict.set_item(key, value)?;
            node = parse_dict(&cfgdict, node, None, defaults, expand_defaults.clone())?;
        }
        Ok(node)
    }).map_err(|e| e.to_string())?;

    if debug {
        println!("{}", node.dump(0, true));
    }

    let mut pre_dict = PreDict::default();
    if !pre_dict.update_from_node(Rc::new(node), None).map_err(|e| e.to_string())? {
        return Err("Failed to generate PreDict from Node".to_string());
    }

    let stdout = io::stdout();
    let mut out = BufWriter::new(stdout.lock());
    if repr_mode {
        writeln!(out, "[").map_err(|e| e.to_string())?;
    }
    let mut count = 0;
    // print and release each result before generating the next dictionary
    while let Some(dict) = pre_dict.get_dicts(true, skipdups).map_err(|e| e.to_string())? {
        if repr_mode {
            print_dict_repr(&mut out, &dict)
        } else {
            print_dict_default(&mut out, count, fullname, contents, &dict)
        }.map_err(|e| e.to_string())?;
        count += 1;
    }
    if repr_mode {
        writeln!(out, "]").map_err(|e| e.to_string())?;
    }
    out.flush().map_err(|e| e.to_string())
}
