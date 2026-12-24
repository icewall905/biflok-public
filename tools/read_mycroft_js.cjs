"use strict";

// Read selected static declarations from workflow Code nodes. Never run the JS.
const fs = require("node:fs");
const { createRequire } = require("node:module");
const path = require("node:path");
const fromWeb = createRequire(path.join(__dirname, "../web/package.json"));
const ts = fromWeb("typescript");

function extract({ code, names, bindings = {} }) {
  const tree = ts.createSourceFile("workflow.js", code, ts.ScriptTarget.Latest, false, ts.ScriptKind.JS);
  if (tree.parseDiagnostics.length) throw Error("workflow JavaScript did not parse");
  const declarations = new Map();
  for (const statement of tree.statements) {
    if (!ts.isVariableStatement(statement)) continue;
    for (const variable of statement.declarationList.declarations) {
      if (ts.isIdentifier(variable.name)) declarations.set(variable.name.text, variable.initializer);
    }
  }
  const nested = new Map();
  function collect(node) {
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && names.includes(node.name.text)) {
      const name = node.name.text;
      nested.set(name, nested.has(name) ? null : node.initializer);
    }
    ts.forEachChild(node, collect);
  }
  collect(tree);
  const active = new Set();
  function get(name) {
    if (Object.hasOwn(bindings, name)) return bindings[name];
    if (active.has(name)) throw Error("recursive declaration");
    const node = declarations.get(name) ?? nested.get(name);
    if (!node) throw Error("missing declaration");
    active.add(name);
    try { return value(node); } finally { active.delete(name); }
  }
  function value(node) {
    if (ts.isStringLiteralLike(node)) return node.text;
    if (ts.isNumericLiteral(node)) return Number(node.text);
    if (ts.isIdentifier(node)) return get(node.text);
    if (node.kind === ts.SyntaxKind.TrueKeyword) return true;
    if (node.kind === ts.SyntaxKind.FalseKeyword) return false;
    if (ts.isParenthesizedExpression(node)) return value(node.expression);
    if (ts.isTaggedTemplateExpression(node) && ts.isPropertyAccessExpression(node.tag)
        && ts.isIdentifier(node.tag.expression) && node.tag.expression.text === "String"
        && node.tag.name.text === "raw" && ts.isNoSubstitutionTemplateLiteral(node.template)) {
      return node.template.getText(tree).slice(1, -1);
    }
    if (ts.isRegularExpressionLiteral(node)) {
      const end = node.text.lastIndexOf("/");
      return { pattern: node.text.slice(1, end), flags: node.text.slice(end + 1) };
    }
    if (ts.isArrayLiteralExpression(node)) return node.elements.map(value);
    if (ts.isObjectLiteralExpression(node)) return Object.fromEntries(node.properties.map(property => {
      if (!ts.isPropertyAssignment(property) || !(ts.isIdentifier(property.name) || ts.isStringLiteralLike(property.name))) {
        throw Error("unsupported property");
      }
      return [property.name.text, value(property.initializer)];
    }));
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      const left = value(node.left), right = value(node.right);
      if (typeof left === "string" && typeof right === "string") return left + right;
    }
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsEqualsEqualsToken) {
      return value(node.left) === value(node.right);
    }
    if (ts.isConditionalExpression(node)) return value(value(node.condition) ? node.whenTrue : node.whenFalse);
    if (ts.isNewExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === "RegExp") {
      const [pattern, flags = ""] = node.arguments.map(value);
      if (typeof pattern === "string" && typeof flags === "string") return { pattern, flags };
    }
    if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression) && node.expression.name.text === "test") {
      return value(node.expression.expression);
    }
    throw Error("unsupported static expression");
  }
  return Object.fromEntries(names.map(name => {
    try { return [name, get(name)]; } catch (error) { throw Error(`${name}: ${error.message}`); }
  }));
}

try {
  const nodes = JSON.parse(fs.readFileSync(0, "utf8"));
  const result = {};
  for (const [name, selected] of Object.entries(nodes)) {
    try { result[name] = extract(selected); } catch (error) { throw Error(`${name}: ${error.message}`); }
  }
  process.stdout.write(JSON.stringify(result));
} catch (error) {
  process.stderr.write(error.message);
  process.exitCode = 1;
}
