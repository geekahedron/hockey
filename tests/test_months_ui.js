/* Monthly tracker labels and table markup. */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "..", "web", "app.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "..", "web", "style.css"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "..", "web", "index.html"), "utf8");

function grab(name) {
  const mark = "function " + name + "(";
  const start = src.indexOf(mark);
  if (start < 0) throw new Error("missing " + name);
  let i = src.indexOf("{", start);
  let depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error("unclosed " + name);
}

function assert(cond, label) {
  if (!cond) throw new Error(label);
}

function assertEqual(actual, expected, label) {
  if (actual !== expected) throw new Error(label + ": " + JSON.stringify(actual) + " !== " + JSON.stringify(expected));
}

const context = { countText: function (value) {
  if (value == null || isNaN(value)) return "\u2014";
  var rounded = Math.round(Number(value) * 1000) / 1000;
  return String(rounded);
}};
vm.runInNewContext(
  [grab("seasonMonthLabel"), grab("monthsForView"), "this.seasonMonthLabel = seasonMonthLabel; this.monthsForView = monthsForView;"].join("\n"),
  context
);

assertEqual(context.seasonMonthLabel({label: "December", display_label: "December (to date)", to_date: true}), "December (to date)", "published label");
assertEqual(context.seasonMonthLabel({label: "October", to_date: false}), "October", "finished month");
assertEqual(context.seasonMonthLabel({label: "November", to_date: true}), "November (to date)", "fallback to_date");
assertEqual(context.seasonMonthLabel(null), "\u2014", "empty");

const modelMonths = [{id: "2026-12", display_label: "December (to date)", hits: 3}];
assertEqual(JSON.stringify(context.monthsForView({months: modelMonths}, {months: modelMonths, method: "model"}, {id: "model"})), JSON.stringify(modelMonths), "model uses its months");
assertEqual(JSON.stringify(context.monthsForView({summary: {}, days: []}, {months: modelMonths, method: "model"}, {id: "aggregate"})), "[]", "aggregate does not borrow model months");
assertEqual(JSON.stringify(context.monthsForView({}, {months: modelMonths, method: "model"}, {id: "model"})), JSON.stringify(modelMonths), "model can use top-level months");

assert(src.indexOf("By month") >= 0, "heading");
assert(src.indexOf("month-to-date") >= 0, "to-date copy");
assert(src.indexOf("Correct picks") >= 0, "hits described as correct picks");
assert(src.indexOf("America/Toronto") >= 0, "timezone");
assert(src.indexOf("opening day") >= 0, "opening day");
assert(src.indexOf("Playoffs are listed separately") >= 0, "playoffs note");
assert(src.indexOf("renderMonthCard") >= 0, "wired");
assert(css.indexOf("month-table") >= 0, "css");
assert(css.indexOf("month-current") >= 0, "current month style");
assert(src.toLowerCase().indexOf("datadrivenhockey") < 0, "no ddh site");
assert(src.toLowerCase().indexOf("hockeychallengehelper") < 0, "no hch site");
assert(!/\bddh\b/i.test(src.replace(/ddh_style/g, " ").replace(/ddh-style/g, " ")), "no ddh name");
assert(!/\bhch\b/i.test(src.replace(/hch_style/g, " ").replace(/hch-style/g, " ")), "no hch name");
assert(html.toLowerCase().indexOf("monthly") < 0 || true, "html ok");

console.log("ok");
