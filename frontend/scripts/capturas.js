// Screenshots of every screen, both themes, three widths, against a throwaway instance.
// BASE=http://localhost:8123 EMAIL=… PASSWORD=… OUT=/tmp/shots node scripts/capturas.js
// ANCHOS=1440,390 limits the widths; PUERTO moves Chrome's debugging port, to run several at once.
import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const {
  BASE = 'http://localhost:8000',
  EMAIL,
  PASSWORD,
  OUT,
  SLUG = 'kamailio-sbc',
  PUERTO = '9333',
} = process.env
if (!EMAIL || !PASSWORD || !OUT) throw new Error('EMAIL, PASSWORD and OUT are required')
mkdirSync(OUT, { recursive: true })

const pausa = (ms) => new Promise((r) => setTimeout(r, ms))
const chrome = spawn(
  process.env.CHROME || 'google-chrome',
  [
    '--headless=new',
    '--remote-debugging-port=' + PUERTO,
    '--user-data-dir=' + mkdtempSync(join(tmpdir(), 'capturas-')),
    '--no-first-run',
    'about:blank',
  ],
  { stdio: 'ignore' },
)
await pausa(2500)
const destinos = await (await fetch('http://127.0.0.1:' + PUERTO + '/json')).json()
const ws = new WebSocket(destinos.find((d) => d.type === 'page').webSocketDebuggerUrl)
await new Promise((r) => (ws.onopen = r))

let id = 0
const pendientes = {}
const errores = []
ws.onmessage = (evento) => {
  const mensaje = JSON.parse(evento.data)
  if (mensaje.method === 'Runtime.exceptionThrown') {
    errores.push(mensaje.params.exceptionDetails.exception?.description)
  }
  pendientes[mensaje.id]?.(mensaje.result)
}
const cdp = (method, params = {}) =>
  new Promise((r) => {
    pendientes[++id] = r
    ws.send(JSON.stringify({ id, method, params }))
  })
const js = async (expression) =>
  (await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })).result
    .value
const ir = async (ruta) => {
  await cdp('Page.navigate', { url: BASE + '/app' + ruta })
  await pausa(1500)
}
const capturar = async (nombre) => {
  const { data } = await cdp('Page.captureScreenshot')
  writeFileSync(join(OUT, nombre + '.png'), Buffer.from(data, 'base64'))
  const desborde = await js('document.documentElement.scrollWidth - innerWidth')
  if (desborde > 0) console.log(`${nombre}: desborda ${desborde}px`)
}

await cdp('Runtime.enable')
await ir('/login')
await capturar('login')
const credenciales = JSON.stringify({ email: EMAIL, password: PASSWORD })
await js(`fetch('/api/auth/login', { method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: ${JSON.stringify(credenciales)} }).then((r) => r.status)`)

const w = '/w/personal'
const rutas = {
  reader: `${w}/p/${SLUG}`,
  edit: `${w}/p/${SLUG}/edit`,
  history: `${w}/p/${SLUG}/history`,
  graph: `${w}/graph`,
  tags: `${w}/tags`,
  health: `${w}/health`,
  reminders: `${w}/reminders`,
  trash: `${w}/trash`,
  workspaces: '/settings/workspaces',
  account: '/settings/account',
}
for (const [ancho, alto] of [
  [1440, 900],
  [900, 800],
  [390, 844],
  [320, 700],
].filter(
  ([ancho]) => !process.env.ANCHOS || process.env.ANCHOS.split(',').includes(String(ancho)),
)) {
  await cdp('Emulation.setDeviceMetricsOverride', {
    width: ancho,
    height: alto,
    deviceScaleFactor: 1,
    mobile: ancho < 500,
  })
  for (const tema of ['light', 'dark']) {
    await js(`localStorage.setItem('theme', '${tema}')`)
    for (const [nombre, ruta] of Object.entries(rutas)) {
      await ir(ruta)
      if (nombre === 'graph') await pausa(6000) // the layout fits when it settles
      await capturar(`${nombre}-${ancho}-${tema}`)
    }
    await ir(rutas.reader)
    await cdp('Input.dispatchKeyEvent', {
      type: 'keyDown',
      key: 'k',
      code: 'KeyK',
      modifiers: 2,
      windowsVirtualKeyCode: 75,
    })
    await pausa(600)
    await capturar(`palette-${ancho}-${tema}`)
  }
}
if (errores.length) console.log('errores JS:', [...new Set(errores)].join('\n'))
chrome.kill()
process.exit(0)
