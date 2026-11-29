// Copies the exported page into the Python package and stamps it with a hash of the sources it was
// built from, so a Python test can tell when the committed build has gone stale.
//
//   web/out/**  ->  freehands/web/static/**
//
// Everything in static/ is build output; do not edit it by hand.
import { createHash } from "node:crypto"
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs"
import { dirname, join, relative, sep } from "node:path"
import { fileURLToPath } from "node:url"

const web = join(dirname(fileURLToPath(import.meta.url)), "..")
const out = join(web, "out")
const target = join(web, "..", "freehands", "web", "static")

// The same walk, in the same order, is done by tests/test_web.py — keep the two in step.
export const SOURCES = ["src", "public", "package.json", "package-lock.json", "next.config.mjs", "postcss.config.mjs", "tsconfig.json"]

function files(path) {
  if (!existsSync(path)) return []
  if (statSync(path).isFile()) return [path]
  return readdirSync(path).sort().flatMap((name) => files(join(path, name)))
}

export function sourceHash() {
  const hash = createHash("sha256")
  for (const entry of SOURCES) {
    for (const file of files(join(web, entry))) {
      hash.update(relative(web, file).split(sep).join("/"))
      hash.update("\0")
      hash.update(readFileSync(file))
      hash.update("\0")
    }
  }
  return hash.digest("hex")
}

if (!existsSync(join(out, "index.html"))) {
  console.error("no web/out/index.html — run `next build` first")
  process.exit(1)
}
rmSync(target, { recursive: true, force: true })
mkdirSync(target, { recursive: true })
cpSync(out, target, { recursive: true })
writeFileSync(join(target, "build.json"), JSON.stringify({ sources: sourceHash() }) + "\n")
console.log(`published ${files(target).length} files to freehands/web/static`)
