import dynamic from "next/dynamic"
import Head from "next/head"

// The whole page is drawn in the browser. The exported index.html is an empty shell, so it carries
// no inline style or script for the server's Content-Security-Policy to block.
const App = dynamic(() => import("@/components/app/App"), { ssr: false })

export default function Home() {
  return (
    <>
      <Head>
        <title>FreeHands</title>
        <meta name="viewport" content="width=device-width, initial-scale=1" />
      </Head>
      <App />
    </>
  )
}
