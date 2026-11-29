import { Head, Html, Main, NextScript } from "next/document"

// Dark is the default, as before; theme.js switches to light before the first paint if the person chose it.
export default function Document() {
  return (
    <Html lang="zh-CN" data-theme="dark">
      <Head>
        <link rel="icon" href="/static/logo.svg" type="image/svg+xml" />
        {/* eslint-disable-next-line @next/next/no-sync-scripts */}
        <script src="/static/theme.js" />
      </Head>
      <body>
        <Main />
        <NextScript />
      </body>
    </Html>
  )
}
