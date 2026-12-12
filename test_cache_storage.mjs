import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

// Exercise the pure helpers without loading the application's browser event handlers.
const source = readFileSync(new URL("./home_ui/tools.js", import.meta.url), "utf8");
const {buildCacheTree, cacheTotal, formatBytes} = runInNewContext(
  source.slice(source.indexOf("function formatBytes"), source.indexOf("function cachePath")) +
  "\n({buildCacheTree, cacheTotal, formatBytes})"
);
const file = (path, size) => ({path, size, kind: "file"});
const dir = path => ({path, kind: "directory"});
const link = {path: "link", kind: "link"};
const {root, issues} = buildCacheTree([
  file("a/b/header", 157), file("a/b/bigThumb.webp", 108382), dir("a/b"),
  file("a/b/C_livery", 282641), dir("a"), link, dir("empty"), file("zero", 0),
]);
assert.equal(issues.length, 0);
assert.equal(root.size, 391180);
assert.equal(root.children[0].children[0].size, root.size);
assert.equal(formatBytes(root.size), "382.01 KiB");
assert.equal(root.children.map(item => item.name).join(), "a,empty,zero,link");
assert.equal(root.children[1].size, 0);
assert.equal(root.children[3].size, null);
assert.equal(cacheTotal([{size: 512}, {size: 512}, {size: null}]), "已统计 1 KiB，另有 1 项大小未知");
assert.equal(cacheTotal([{size: null}]), "大小未知");
assert.equal(buildCacheTree([dir("a"), file("a/b", null)]).root.size, null);
for (const files of [[link, file("link/x", 1)], [dir("a"), dir("a")], [file("../x", 1)],
  [file("a/b", 1)], [file("a", 1), dir("a/b")]]) {
  assert.ok(buildCacheTree(files).issues.length);
}
const deep = Array.from({length: 500}, (_, i) => dir("d/".repeat(i) + "d"));
assert.equal(buildCacheTree([...deep, file("d/".repeat(500) + "f", 7)]).root.size, 7);
assert.equal(buildCacheTree(Array.from({length: 2000}, (_, i) => file(String(i), 1))).root.size, 2000);
