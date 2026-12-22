// Fails on a literal colour (they live in static/css/design-tokens.css) and on literal text in a label attribute
// (oxlint covers text between tags). Reads the syntax tree, so comments don't count.
import { globSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const NAMED = new Set(
  `aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown burlywood
  cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray
  darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen
  darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue dimgray dimgrey dodgerblue
  firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod gray green greenyellow grey honeydew
  hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
  lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen lightskyblue lightslategray
  lightslategrey lightsteelblue lightyellow lime limegreen linen magenta maroon mediumaquamarine mediumblue
  mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen mediumturquoise mediumvioletred
  midnightblue mintcream mistyrose moccasin navajowhite navy oldlace olive olivedrab orange orangered orchid
  palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum powderblue purple
  rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna silver skyblue
  slateblue slategray slategrey snow springgreen steelblue tan teal thistle tomato turquoise violet wheat white
  whitesmoke yellow yellowgreen`.split(/\s+/),
);
const LITERAL =
  /#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b|\b(?:rgba?|hsla?|hwb|oklch|oklab|lab|lch|color|color-mix)\(/i;
const COLOUR_NAME = /colou?r|fill|stroke|background|border|shadow|outline|caret|^--/i;
const LABEL = /^(?:aria-(?:label|description|roledescription|placeholder|valuetext)|alt|title|placeholder|label)$/;
const TRANSLATE = new Set(["t", "tn"]);
const COLOUR_HINT = "use a token from static/css/design-tokens.css";
const TEXT_HINT = "use the message catalogue";

const withoutTokens = (text) => text.replace(/var\([^)]*\)|--[\w-]+/g, " ");
const named = (text) =>
  withoutTokens(text)
    .toLowerCase()
    .split(/[^a-z-]+/)
    .find((word) => NAMED.has(word));

/** A literal colour in any text; `isColour` when the text is the value of a colour property. */
function colourIn(text, isColour) {
  const literal = LITERAL.exec(text)?.[0];
  if (literal) return literal;
  if (isColour) return named(text);
  // Tailwind's arbitrary values: text-[red], [color:red]
  for (const [, value] of text.matchAll(/\[([^\]]+)\]/g)) {
    const name = named(value);
    if (name) return name;
  }
  return undefined;
}

/** Same length and lines, so that positions stay right. */
const blank = (match) => match.replace(/[^\n]/g, " ");

function checkCss(css) {
  const found = [];
  const text = css.replace(/\/\*[\s\S]*?\*\//g, blank);
  for (const match of text.matchAll(/([\w-]+)\s*:\s*([^;{}]+)(?=[;}])|@apply\s+([^;}]+)/g)) {
    const colour = colourIn(match[2] ?? match[3], COLOUR_NAME.test(match[1] ?? ""));
    if (colour) found.push({ index: match.index, what: colour, hint: COLOUR_HINT });
  }
  return found;
}

function checkMarkup(html) {
  const found = [];
  const text = html.replace(/<!--[\s\S]*?-->/g, blank);
  for (const match of text.matchAll(/([\w-]+)\s*=\s*"([^"]*)"/g)) {
    const colour = colourIn(match[2], COLOUR_NAME.test(match[1]) || match[1] === "style");
    if (colour) found.push({ index: match.index, what: colour, hint: COLOUR_HINT });
  }
  return found;
}

const comparison = new Set([
  ts.SyntaxKind.EqualsEqualsEqualsToken,
  ts.SyntaxKind.ExclamationEqualsEqualsToken,
  ts.SyntaxKind.EqualsEqualsToken,
  ts.SyntaxKind.ExclamationEqualsToken,
]);

const isText = (node) =>
  ts.isStringLiteralLike(node) || ts.isTemplateHead(node) || ts.isTemplateMiddleOrTemplateTail(node);

function checkScript(file, source) {
  const found = [];
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);

  function visit(node, inColour, inLabel) {
    let colour = inColour;
    let label = inLabel;
    if (ts.isJsxAttribute(node) || ts.isPropertyAssignment(node)) {
      const name = ts.isStringLiteralLike(node.name) ? node.name.text : node.name.getText(tree);
      colour ||= COLOUR_NAME.test(name);
      label = ts.isJsxAttribute(node) && LABEL.test(name);
      if (node.initializer) visit(node.initializer, colour, label);
      return;
    }
    if (label) {
      if (ts.isCallExpression(node) && TRANSLATE.has(node.expression.getText(tree))) label = false;
      if (ts.isBinaryExpression(node) && comparison.has(node.operatorToken.kind)) label = false;
    }
    if (isText(node)) {
      const literal = colourIn(node.text, colour);
      if (literal) found.push({ index: node.getStart(tree), what: literal, hint: COLOUR_HINT });
      if (label && /\p{L}/u.test(node.text)) found.push({ index: node.getStart(tree), what: node.text, hint: TEXT_HINT });
    }
    ts.forEachChild(node, (child) => visit(child, colour, label));
  }
  visit(tree, false, false);
  return found;
}

export function check(file, source) {
  const run = file.endsWith(".css") ? checkCss : file.endsWith(".html") || file.endsWith(".svg") ? checkMarkup : (text) => checkScript(file, text);
  return run(source).map(({ index, what, hint }) => `${file}:${source.slice(0, index).split("\n").length}: ${what} (${hint})`);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const root = fileURLToPath(new URL("..", import.meta.url));
  const files = ["index.html", ...globSync("src/**/*.{ts,tsx,css,svg}", { cwd: root })].filter(
    (file) => !/^src\/generated\/|\.test\.tsx?$/.test(file),
  );
  const problems = files.flatMap((file) => check(file, readFileSync(`${root}/${file}`, "utf8")));
  for (const problem of problems) console.error(problem);
  process.exit(problems.length ? 1 : 0);
}
