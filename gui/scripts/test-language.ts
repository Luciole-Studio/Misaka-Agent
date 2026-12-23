// Existing UI fixtures exercise the Chinese locale; language tests select others explicitly.
if (typeof window !== 'undefined')
  Object.defineProperty(window.navigator, 'language', { configurable: true, value: 'zh-CN' })
else if (typeof navigator !== 'undefined')
  Object.defineProperty(navigator, 'language', { configurable: true, value: 'zh-CN' })
