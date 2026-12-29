//! Kotlin extraction via `tree-sitter-kotlin-ng` (tree-sitter 0.25 compatible).
//!
//! Mirrors the Java extractor's qualified-name and call-resolution model:
//! package declarations supply the module, types are `module.Type`, and
//! members are `module.Type.member`.

use std::collections::{BTreeMap, BTreeSet};

use tree_sitter::{Node, Parser};

use super::{ExtractedFile, Import, UnresolvedCall};
use crate::model::{CallSite, Edge, Node as GraphNode, NodeType, ReferenceEdge, ReferenceEdgeKind};

struct Parent {
    name: String,
    class: String,
}

struct Ctx<'a> {
    module: &'a str,
    by_simple_name: BTreeMap<String, Vec<String>>,
    types: BTreeMap<String, String>,
    class_bases: Vec<(String, String)>,
    known: BTreeSet<String>,
    out: ExtractedFile,
}

pub fn extract<'a>(module: &'a str, source: &'a str) -> Result<ExtractedFile, super::Error> {
    let mut parser = Parser::new();
    parser
        .set_language(&tree_sitter_kotlin_ng::LANGUAGE.into())
        .map_err(|e| super::Error::Parse(e.to_string()))?;
    let tree = parser
        .parse(source, None)
        .ok_or_else(|| super::Error::Parse("no tree produced".to_string()))?;

    let root = tree.root_node();
    let bytes = source.as_bytes();
    let package = package_name(root, bytes).unwrap_or_else(|| module.to_string());
    let module: &str = &package;
    let mut ctx = Ctx {
        module,
        by_simple_name: BTreeMap::new(),
        types: BTreeMap::new(),
        class_bases: Vec::new(),
        known: BTreeSet::new(),
        out: ExtractedFile::parsed(root),
    };

    collect_definitions(root, bytes, &mut ctx);

    let mut parents = Vec::new();
    let mut classes = Vec::new();
    walk_calls(root, bytes, &mut parents, &mut classes, &mut ctx);

    resolve_inheritance(&mut ctx);
    finalize(&mut ctx.out);
    ctx.out.class_bases = ctx.class_bases.clone();
    ctx.out.class_bases.sort();
    ctx.out.class_bases.dedup();
    Ok(ctx.out)
}

fn package_name<'a>(root: Node<'a>, src: &'a [u8]) -> Option<String> {
    let mut cursor = root.walk();
    for child in root.named_children(&mut cursor) {
        if child.kind() == "package_header" {
            return first_named(child)
                .and_then(|n| n.utf8_text(src).ok())
                .map(str::to_string);
        }
    }
    None
}

fn collect_definitions<'a>(node: Node<'a>, src: &'a [u8], ctx: &mut Ctx<'a>) {
    match node.kind() {
        "class_declaration" | "object_declaration" => {
            if let Some(name) = field_name(node, src) {
                let qname = format!("{}.{}", ctx.module, name);
                let node_type = declaration_type(node, src);
                ctx.types
                    .entry(name.clone())
                    .or_insert_with(|| qname.clone());
                register_symbol(ctx, &name, &qname);
                ctx.out.nodes.push(graph_node(&qname, node, node_type));
                if node.kind() == "class_declaration" {
                    collect_bases(node, src, &qname, ctx);
                }
                collect_members(node, src, &name, ctx);
            }
        }
        "function_declaration" => {
            if let Some(name) = field_name(node, src) {
                let qname = format!("{}.{}", ctx.module, name);
                register_symbol(ctx, &name, &qname);
                ctx.out
                    .nodes
                    .push(graph_node(&qname, node, NodeType::Function));
            }
        }
        _ => {
            let mut cursor = node.walk();
            for child in node.named_children(&mut cursor) {
                collect_definitions(child, src, ctx);
            }
        }
    }
}

fn declaration_type<'a>(node: Node<'a>, src: &'a [u8]) -> NodeType {
    let mut cursor = node.walk();
    for child in node.children(&mut cursor) {
        if matches!(child.kind(), "interface" | "enum") {
            return if child.kind() == "interface" {
                NodeType::Interface
            } else {
                NodeType::Enum
            };
        }
        if child.kind() == "modifiers" {
            let mut mods = child.walk();
            for modifier in child.named_children(&mut mods) {
                match text(modifier, src).as_str() {
                    "interface" => return NodeType::Interface,
                    "enum" => return NodeType::Enum,
                    _ => {}
                }
            }
        }
        if child.kind() == "enum_class_body" {
            return NodeType::Enum;
        }
    }
    if node.kind() == "object_declaration" {
        NodeType::Object
    } else {
        NodeType::Class
    }
}

fn collect_bases<'a>(node: Node<'a>, src: &'a [u8], class_qname: &str, ctx: &mut Ctx<'a>) {
    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        if child.kind() != "delegation_specifiers" {
            continue;
        }
        let mut specs = child.walk();
        for spec in child.named_children(&mut specs) {
            if let Some(base) = first_type_name(spec, src) {
                ctx.class_bases
                    .push((class_qname.to_string(), base.clone()));
                ctx.out.superclass_names.push(base);
            }
        }
    }
}

fn collect_members<'a>(node: Node<'a>, src: &'a [u8], class_name: &str, ctx: &mut Ctx<'a>) {
    let mut cursor = node.walk();
    let body = node
        .named_children(&mut cursor)
        .find(|child| matches!(child.kind(), "class_body" | "enum_class_body"));
    let Some(body) = body else {
        return;
    };
    let mut cursor = body.walk();
    for child in body.named_children(&mut cursor) {
        match child.kind() {
            "function_declaration" => {
                if let Some(name) = field_name(child, src) {
                    let qname = format!("{}.{}.{}", ctx.module, class_name, name);
                    register_symbol(ctx, &name, &qname);
                    ctx.out
                        .nodes
                        .push(graph_node(&qname, child, NodeType::Method));
                }
            }
            "property_declaration" => {
                if let Some(name) = property_name(child, src) {
                    let qname = format!("{}.{}.{}", ctx.module, class_name, name);
                    register_symbol(ctx, &name, &qname);
                    ctx.out
                        .nodes
                        .push(graph_node(&qname, child, NodeType::Property));
                }
            }
            "secondary_constructor" => {
                let qname = format!("{}.{}.<init>", ctx.module, class_name);
                register_symbol(ctx, "<init>", &qname);
                ctx.out
                    .nodes
                    .push(graph_node(&qname, child, NodeType::Constructor));
            }
            _ => {}
        }
    }
}

fn walk_calls<'a>(
    node: Node<'a>,
    src: &'a [u8],
    parents: &mut Vec<Parent>,
    classes: &mut Vec<String>,
    ctx: &mut Ctx<'a>,
) {
    match node.kind() {
        "class_declaration" | "object_declaration" => {
            if let Some(name) = field_name(node, src) {
                classes.push(name);
                let mut cursor = node.walk();
                for child in node.named_children(&mut cursor) {
                    if matches!(child.kind(), "class_body" | "enum_class_body") {
                        walk_calls(child, src, parents, classes, ctx);
                    }
                }
                classes.pop();
            }
        }
        "function_declaration" | "secondary_constructor" => {
            let class = classes.last().cloned().unwrap_or_default();
            let name = if node.kind() == "secondary_constructor" {
                "<init>".to_string()
            } else {
                field_name(node, src).unwrap_or_default()
            };
            if !name.is_empty() {
                parents.push(Parent { name, class });
                let mut cursor = node.walk();
                for child in node.named_children(&mut cursor) {
                    walk_calls(child, src, parents, classes, ctx);
                }
                parents.pop();
            }
        }
        "call_expression" => {
            handle_call(node, src, parents, ctx);
            let mut cursor = node.walk();
            for child in node.named_children(&mut cursor) {
                walk_calls(child, src, parents, classes, ctx);
            }
        }
        "constructor_invocation" => {
            handle_creation(node, src, parents, ctx);
            let mut cursor = node.walk();
            for child in node.named_children(&mut cursor) {
                walk_calls(child, src, parents, classes, ctx);
            }
        }
        "import" => collect_import(node, src, ctx),
        _ => {
            let mut cursor = node.walk();
            for child in node.named_children(&mut cursor) {
                walk_calls(child, src, parents, classes, ctx);
            }
        }
    }
}

fn enclosing_callable(module: &str, parents: &[Parent]) -> Option<String> {
    let p = parents.last()?;
    if p.class.is_empty() {
        Some(format!("{module}.{}", p.name))
    } else {
        Some(format!("{module}.{}.{}", p.class, p.name))
    }
}

fn handle_call<'a>(node: Node<'a>, src: &'a [u8], parents: &[Parent], ctx: &mut Ctx<'a>) {
    let Some(function) = first_named(node) else {
        return;
    };
    let (simple, receiver) = match function.kind() {
        "identifier" => (text(function, src), None),
        "navigation_expression" => {
            let mut parts = Vec::new();
            let mut cursor = function.walk();
            for child in function.named_children(&mut cursor) {
                parts.push(child);
            }
            if parts.len() < 2 {
                return;
            }
            let receiver_kind = parts[0].kind().to_string();
            let receiver_text = text(parts[0], src);
            (
                text(parts[parts.len() - 1], src),
                Some((receiver_kind, receiver_text)),
            )
        }
        _ => return,
    };
    if simple.is_empty() {
        return;
    }
    let Some(caller) = enclosing_callable(ctx.module, parents) else {
        return;
    };

    let current_class = parents.last().map(|p| p.class.clone()).unwrap_or_default();
    let mut target = None;
    let receiver_kind = receiver.as_ref().map(|(kind, _)| kind.as_str());
    match receiver_kind {
        None if !current_class.is_empty() => {
            let q = format!("{}.{}.{}", ctx.module, current_class, simple);
            if ctx.known.contains(&q) {
                target = Some(q);
            }
        }
        Some("this") if !current_class.is_empty() => {
            let q = format!("{}.{}.{}", ctx.module, current_class, simple);
            if ctx.known.contains(&q) {
                target = Some(q);
            }
        }
        Some(name) => {
            let q = format!("{}.{}.{}", ctx.module, name, simple);
            if ctx.known.contains(&q) {
                target = Some(q);
            }
        }
        None => {}
    }
    if target.is_none() {
        target = unique_match(ctx, &simple);
    }

    match target {
        Some(target) if target != caller => ctx.out.edges.push(Edge {
            source: caller,
            destination: target,
            call_sites: vec![CallSite {
                line: node.start_position().row + 1,
                column: node.start_position().column + 1,
            }],
        }),
        Some(_) => {}
        None => ctx.out.unresolved_calls.push(UnresolvedCall {
            caller,
            callee_simple: simple,
            line: node.start_position().row + 1,
            column: node.start_position().column + 1,
        }),
    }
}

fn handle_creation<'a>(node: Node<'a>, src: &'a [u8], parents: &[Parent], ctx: &mut Ctx<'a>) {
    let Some(caller) = enclosing_callable(ctx.module, parents) else {
        return;
    };
    let Some(ty) = first_type_name(node, src) else {
        return;
    };
    let q = format!("{}.{}.<init>", ctx.module, ty);
    if ctx.known.contains(&q) && q != caller {
        ctx.out.edges.push(Edge {
            source: caller,
            destination: q,
            call_sites: vec![CallSite {
                line: node.start_position().row + 1,
                column: node.start_position().column + 1,
            }],
        });
    }
}

fn unique_match(ctx: &Ctx, simple: &str) -> Option<String> {
    match ctx.by_simple_name.get(simple) {
        Some(qnames) if qnames.len() == 1 => qnames.first().cloned(),
        _ => None,
    }
}

fn resolve_inheritance(ctx: &mut Ctx) {
    let inherits: Vec<ReferenceEdge> = ctx
        .class_bases
        .iter()
        .filter_map(|(class, base)| {
            let base_qname = ctx.types.get(base)?;
            (base_qname != class).then(|| ReferenceEdge {
                src: class.clone(),
                dst: base_qname.clone(),
                kind: ReferenceEdgeKind::Inherits,
            })
        })
        .collect();
    ctx.out.reference_edges.extend(inherits);
}

fn first_type_name<'a>(node: Node<'a>, src: &'a [u8]) -> Option<String> {
    match node.kind() {
        "user_type" => first_named(node)
            .and_then(|n| n.utf8_text(src).ok())
            .map(str::to_string),
        "identifier" | "type_identifier" => node.utf8_text(src).ok().map(str::to_string),
        _ => {
            let mut cursor = node.walk();
            for child in node.named_children(&mut cursor) {
                if matches!(
                    child.kind(),
                    "value_arguments" | "function_body" | "block" | "class_body"
                ) {
                    continue;
                }
                if let Some(name) = first_type_name(child, src) {
                    return Some(name);
                }
            }
            None
        }
    }
}

fn collect_import<'a>(node: Node<'a>, src: &'a [u8], ctx: &mut Ctx<'a>) {
    if let Some(module) = first_named(node).and_then(|n| n.utf8_text(src).ok()) {
        ctx.out.imports.push(Import {
            module: module.to_string(),
        });
    }
}

fn register_symbol(ctx: &mut Ctx, _name: &str, qname: &str) {
    ctx.known.insert(qname.to_string());
    if let Some(simple) = qname.rsplit('.').next() {
        ctx.by_simple_name
            .entry(simple.to_string())
            .or_default()
            .push(qname.to_string());
    }
}

fn first_named<'a>(node: Node<'a>) -> Option<Node<'a>> {
    let mut cursor = node.walk();
    let first = node.named_children(&mut cursor).next();
    first
}

fn property_name<'a>(node: Node<'a>, src: &'a [u8]) -> Option<String> {
    let mut cursor = node.walk();
    let declaration = node
        .named_children(&mut cursor)
        .find(|child| child.kind() == "variable_declaration");
    declaration
        .and_then(first_named)
        .and_then(|n| n.utf8_text(src).ok())
        .map(str::to_string)
}

fn text<'a>(node: Node<'a>, src: &'a [u8]) -> String {
    node.utf8_text(src).unwrap_or("").to_string()
}

fn field_name<'a>(node: Node<'a>, src: &'a [u8]) -> Option<String> {
    node.child_by_field_name("name")
        .and_then(|n| n.utf8_text(src).ok())
        .map(str::to_string)
}

fn graph_node<'a>(qname: &str, node: Node<'a>, node_type: NodeType) -> GraphNode {
    GraphNode {
        fully_qualified_name: qname.to_string(),
        file_path: String::new(),
        line_start: node.start_position().row + 1,
        line_end: node.end_position().row + 1,
        col_start: node.start_position().column + 1,
        node_type,
    }
}

fn finalize(out: &mut ExtractedFile) {
    out.nodes
        .sort_by(|a, b| a.fully_qualified_name.cmp(&b.fully_qualified_name));
    out.nodes
        .dedup_by(|a, b| a.fully_qualified_name == b.fully_qualified_name);
    out.edges.sort_by(|a, b| {
        (a.source.as_str(), a.destination.as_str())
            .cmp(&(b.source.as_str(), b.destination.as_str()))
    });
    out.edges.dedup();
    out.reference_edges.sort_by(|a, b| {
        (a.src.as_str(), a.dst.as_str(), a.kind as u8).cmp(&(
            b.src.as_str(),
            b.dst.as_str(),
            b.kind as u8,
        ))
    });
    out.reference_edges.dedup();
    out.imports.sort_by(|a, b| a.module.cmp(&b.module));
    out.imports.dedup();
    out.unresolved_calls.sort_by(|a, b| {
        (
            a.caller.as_str(),
            a.callee_simple.as_str(),
            a.line,
            a.column,
        )
            .cmp(&(
                b.caller.as_str(),
                b.callee_simple.as_str(),
                b.line,
                b.column,
            ))
    });
    out.unresolved_calls.dedup();
}

#[cfg(test)]
mod tests {
    use crate::extract::ExtractedFile;

    fn qnames(out: &ExtractedFile) -> Vec<&str> {
        out.nodes
            .iter()
            .map(|n| n.fully_qualified_name.as_str())
            .collect()
    }

    #[test]
    fn extracts_classes_interfaces_objects_enums_and_members() {
        let cases = [
            (
                "package demo\ninterface Api { fun call(): Unit }\n",
                vec!["demo.Api", "demo.Api.call"],
            ),
            ("package demo\nenum class Kind { A, B }\n", vec!["demo.Kind"]),
            (
                "package demo\nobject Registry { val items: String = \"x\" }\n",
                vec!["demo.Registry", "demo.Registry.items"],
            ),
            (
                "package demo\nclass Greeter(private val name: String) {\n    val count: Int = 1\n    fun greet(): String = helper(name)\n    private fun helper(value: String): String = value\n}\n",
                vec![
                    "demo.Greeter",
                    "demo.Greeter.count",
                    "demo.Greeter.greet",
                    "demo.Greeter.helper",
                ],
            ),
            (
                "package demo\nopen class Base { fun baseFn() {} }\n",
                vec!["demo.Base", "demo.Base.baseFn"],
            ),
            (
                "package demo\nfun topLevel(a: Int): Int = a\n",
                vec!["demo.topLevel"],
            ),
        ];
        for (src, expected) in cases {
            let out = super::extract("file.module", src).unwrap();
            let names = qnames(&out);
            for name in expected {
                assert!(names.contains(&name), "missing {name} in {names:?}");
            }
        }
    }

    #[test]
    fn resolves_unqualified_and_this_calls_within_a_class() {
        let src = r#"
package demo
class A {
    fun one() { this.two(); three() }
    fun two() {}
    fun three() {}
}
"#;
        let out = super::extract("demo", src).unwrap();
        assert!(out
            .edges
            .iter()
            .any(|e| e.source == "demo.A.one" && e.destination == "demo.A.two"));
        assert!(out
            .edges
            .iter()
            .any(|e| e.source == "demo.A.one" && e.destination == "demo.A.three"));
    }

    #[test]
    fn records_imports_and_inheritance() {
        let src = r#"
package demo
import java.util.List
import com.example.other.Thing

class A : Base(), Api { fun run() {} }
open class Base {}
interface Api {}
"#;
        let out = super::extract("demo", src).unwrap();
        assert!(out.imports.iter().any(|i| i.module == "java.util.List"));
        assert!(out
            .imports
            .iter()
            .any(|i| i.module == "com.example.other.Thing"));
        assert!(out
            .class_bases
            .iter()
            .any(|(class, base)| class == "demo.A" && base == "Base"));
        assert!(out
            .class_bases
            .iter()
            .any(|(class, base)| class == "demo.A" && base == "Api"));
        assert!(out
            .reference_edges
            .iter()
            .any(|e| e.src == "demo.A" && e.dst == "demo.Base"));
    }

    #[test]
    fn prefers_package_declaration_over_file_derived_module() {
        let src = "package declared.pkg\nclass A\n";
        let out = super::extract("file.derived.module", src).unwrap();
        assert!(qnames(&out).contains(&"declared.pkg.A"));
    }
}
