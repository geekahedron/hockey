/* Injury and returning badges on a player tile. */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "..", "web", "app.js"), "utf8");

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

const names = ["shortDate", "absenceNote", "injuryTitle", "rosterTitle", "statusBadges"];
const context = {};
vm.runInNewContext(
  names.map(grab).join("\n") + "\n" + names.map(function (name) {
    return "this." + name + " = " + name + ";";
  }).join("\n"),
  context
);

function assertEqual(actual, expected, label) {
  if (actual !== expected) {
    throw new Error(label + ": " + JSON.stringify(actual) + " !== " + JSON.stringify(expected));
  }
}

assertEqual(context.shortDate("2026-11-02"), "Nov 2", "date");
assertEqual(context.absenceNote({missed_team_games: 7, last_played: "2026-11-02"}), "missed 7 games, last played Nov 2", "note");
assertEqual(context.absenceNote({missed_team_games: 1, last_played: "2026-11-02"}), "missed 1 game, last played Nov 2", "one game");
assertEqual(context.injuryTitle({status: "DTD", detail: "Upper body", updated: "2026-11-15"}), "Upper body · Nov 15", "tooltip");

const both = context.statusBadges({
  injury: {status: "DTD", detail: "Upper body", updated: "2026-11-15"},
  absence: {missed_team_games: 7, last_played: "2026-11-02"}
});
assertEqual(both.length, 2, "both badges");
assertEqual(both[0].label, "DTD", "designation");
assertEqual(both[0].title, "Upper body · Nov 15", "designation tip");
assertEqual(both[1].label, "Returning", "returning");
assertEqual(both[1].title, "missed 7 games, last played Nov 2", "returning tip");

const short = context.statusBadges({absence: {missed_team_games: 2, last_played: "2026-11-14"}});
assertEqual(short.length, 0, "two games is not a badge");

const removed = context.statusBadges({
  available: false,
  injury: {status: "IR", detail: "Knee", updated: "2026-11-11"},
  absence: {missed_team_games: 5, last_played: "2026-11-02"}
});
assertEqual(removed[0].label, "IR", "removed player still badged");
assertEqual(removed[1].label, "Returning", "removed player can be returning");

if (src.indexOf('class: "pill " + badge.kind') < 0) throw new Error("tile badge is missing");
if (src.indexOf("statusBadges(player)") < 0) throw new Error("popup does not list the badges");

assertEqual(context.rosterTitle({status: "not_on_roster", detail: "AHL, Syracuse Crunch"}), "AHL, Syracuse Crunch", "roster tip");
assertEqual(context.rosterTitle({status: "on_roster"}), "", "on roster has no tip");

const off = context.statusBadges({
  roster: {status: "not_on_roster", label: "Not on NHL roster", detail: "AHL, Syracuse Crunch"}
});
assertEqual(off.length, 1, "roster badge");
assertEqual(off[0].kind, "roster", "roster kind");
assertEqual(off[0].label, "Not on NHL roster", "roster label");
assertEqual(off[0].title, "AHL, Syracuse Crunch", "roster detail");

const onRoster = context.statusBadges({roster: {status: "on_roster"}});
assertEqual(onRoster.length, 0, "on-roster players have no badge");

const allThree = context.statusBadges({
  injury: {status: "DTD", detail: "Upper body", updated: "2026-11-15"},
  roster: {status: "not_on_roster", label: "Not on NHL roster", detail: "AHL, Syracuse Crunch"},
  absence: {missed_team_games: 7, last_played: "2026-11-02"}
});
assertEqual(allThree.length, 3, "injury, roster, and returning");
assertEqual(allThree[1].label, "Not on NHL roster", "roster sits with the other badges");

if (src.indexOf("pill.roster") < 0 && src.indexOf('kind: "roster"') < 0) throw new Error("roster badge kind missing");

console.log("injury badges ok");
