import type { Logger } from 'vite'
import { FOLD_WINDOW_MS, foldBackendRestarts } from '../devProxyLogger'

function fakeLogger(): Logger {
  return {
    info: jest.fn(),
    warn: jest.fn(),
    warnOnce: jest.fn(),
    error: jest.fn(),
    clearScreen: jest.fn(),
    hasErrorLogged: jest.fn(() => false),
    hasWarned: false,
  }
}

function failure(code: string): Error {
  return Object.assign(new Error(`socket failed: ${code}`), { code })
}

describe('foldBackendRestarts', () => {
  it('prints one line for a reload burst instead of one stack per socket', () => {
    const base = fakeLogger()
    const print = base.error
    let clock = 0
    const logger = foldBackendRestarts(base, () => clock)

    for (let i = 0; i < 4; i += 1) {
      logger.error('ws proxy socket error:\nstack', { error: failure('EPIPE') })
      clock += 100
    }

    expect(print).not.toHaveBeenCalled()
    expect(base.warn).toHaveBeenCalledTimes(1)
    expect(base.warn).toHaveBeenCalledWith(expect.stringContaining('EPIPE'), { timestamp: true })
  })

  it('says how many it folded when the next burst starts', () => {
    const base = fakeLogger()
    let clock = 0
    const logger = foldBackendRestarts(base, () => clock)

    logger.error('ws proxy error:\nstack', { error: failure('ECONNRESET') })
    logger.error('http proxy error: /api/x\nstack', { error: failure('ECONNREFUSED') })
    logger.error('http proxy error: /api/y\nstack', { error: failure('ECONNREFUSED') })
    clock = FOLD_WINDOW_MS + 1
    logger.error('ws proxy error:\nstack', { error: failure('ECONNRESET') })

    expect(base.warn).toHaveBeenCalledTimes(2)
    expect(base.warn).toHaveBeenLastCalledWith(expect.stringContaining('2 more were folded'), { timestamp: true })
  })

  it('passes any other proxy error through with its stack', () => {
    const base = fakeLogger()
    const print = base.error
    const logger = foldBackendRestarts(base, () => 0)
    const options = { error: failure('ETIMEDOUT') }

    logger.error('ws proxy socket error:\nstack', options)

    expect(print).toHaveBeenCalledWith('ws proxy socket error:\nstack', options)
    expect(base.warn).not.toHaveBeenCalled()
  })

  it('leaves errors that are not the proxy\'s alone, whatever their code', () => {
    const base = fakeLogger()
    const print = base.error
    const logger = foldBackendRestarts(base, () => 0)
    const options = { error: failure('ECONNRESET') }

    logger.error('Pre-transform error: something', options)

    expect(print).toHaveBeenCalledWith('Pre-transform error: something', options)
  })
})
