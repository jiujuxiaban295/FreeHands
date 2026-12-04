// Bundles the terminal page into one file the Python package ships: ../freehands/tui/freehands-tui.mjs.
// Nobody who only runs FreeHands needs npm; whoever changes tui/src runs `npm run build` and commits the result.
import { createHash } from "node:crypto"
import { mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs"
import { dirname, join, relative } from "node:path"
import { fileURLToPath } from "node:url"
import { build } from "rolldown"

const here = dirname(fileURLToPath(import.meta.url))
const target = join(here, "..", "freehands", "tui")
mkdirSync(target, { recursive: true })

// The same walk, in the same order, is done by tests/test_tui.py — keep the two in step.
export const SOURCES = ["src", "package.json", "package-lock.json", "build.mjs"]
function files(path) {
  if (statSync(path).isFile()) return [path]
  return readdirSync(path).sort().flatMap((name) => files(join(path, name)))
}
const hash = createHash("sha256")
for (const entry of SOURCES) {
  for (const file of files(join(here, entry))) {
    hash.update(relative(here, file).split("\\").join("/"))
    hash.update("\0")
    hash.update(readFileSync(file))
    hash.update("\0")
  }
}

await build({
  input: join(here, "src", "main.ts"),
  platform: "node",
  logLevel: "warn",
  output: {
    file: join(target, "freehands-tui.mjs"),
    format: "esm",
    banner: `// The FreeHands terminal page, built from tui/ by \`npm run build\`. Do not edit by hand.\n` +
      `// sources: ${hash.digest("hex")}\n` +
      `// Bundles @earendil-works/pi-tui (MIT, Earendil Inc.), marked (MIT), marked-cjk-friendly (MIT) and\n` +
      `// get-east-asian-width (MIT, Sindre Sorhus); their licence texts are in freehands/tui/THIRD_PARTY.txt.\n`,
  },
})
console.log("built freehands/tui/freehands-tui.mjs")
