// A small shop with a bug: TELEMETRYOPS_DSN=... npm run demo, then open /checkout?total=0
import express from 'express'
import { expressErrorHandler, init } from '../index.js'

init({ dsn: process.env.TELEMETRYOPS_DSN, environment: 'demo', flushInterval: 500 })

const app = express()
const discounts = { 10: 0.1 }

app.get('/', (_req, res) => res.send('ok'))
app.get('/checkout', (req, res) => {
  const total = Number(req.query.total)
  res.json({ total: total - total * discounts[total].toFixed(2) }) // throws for every total without a discount
})
app.use(expressErrorHandler())
app.use((_err, _req, res, _next) => res.status(500).json({ error: 'checkout failed' }))

const server = app.listen(Number(process.env.PORT ?? 3300), '127.0.0.1', () => {
  console.log(`demo listening on http://127.0.0.1:${server.address().port}`)
})
