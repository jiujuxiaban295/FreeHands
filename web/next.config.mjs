// The page is exported to plain files and handed out by the Python server under /static/.
// There is no Node server at run time, so nothing here may depend on one.
import { dirname } from "node:path"
import { fileURLToPath } from "node:url"

/** @type {import('next').NextConfig} */
const config = {
  // this folder is the whole project, whatever lockfiles sit above it on the machine
  outputFileTracingRoot: dirname(fileURLToPath(import.meta.url)),
  output: "export",
  // the Python server serves the exported folder at /static/<file>; the page itself is at /
  assetPrefix: "/static",
  reactStrictMode: true,
  images: { unoptimized: true },
  // one fixed id, so a rebuild with no source change renames as few files as possible
  generateBuildId: async () => "freehands",
  eslint: { ignoreDuringBuilds: true },
}

export default config
