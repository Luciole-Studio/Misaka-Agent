import { expect, it, vi } from 'vitest'
import { Api } from '../src'
it('openWithoutDesktop', async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ token: 'a-secret' }))
    .mockResolvedValueOnce(
      Response.json({ serverInstanceId: 's', agentVersion: 'dev', apiMajors: [1], capabilities: ['setup'] }),
    )
  const api = new Api(fetcher)
  await api.connect('1234')
  expect(fetcher.mock.calls[1][0]).toBe('/api/hello')
  expect(new Headers(fetcher.mock.calls[1][1].headers).get('Authorization')).toBe('Bearer a-secret')
  expect(JSON.stringify(fetcher.mock.calls.map((a) => a[0]))).not.toContain('a-secret')
})
it('no silent sends, error details on 409', async () => {
  const api = new Api(vi.fn().mockResolvedValue(Response.json({ error: '已更新' }, { status: 409 })))
  await expect(api.post('/sessions', {})).rejects.toThrow('已更新')
})
