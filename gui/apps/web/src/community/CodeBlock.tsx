// Adapted styles and clipboard import, community source in docs/provenance.md
import React, { useEffect, useRef, useState } from 'react'
import { Check, Copy, Code2 } from 'lucide-react'
import { tr, useLocale } from '../locale'
import { clipboardErrorMessage, copyTextToClipboard } from './clipboard'

interface CodeBlockProps {
  language: string
  code: string
}

export const CodeBlock: React.FC<CodeBlockProps> = ({ language, code }) => {
  useLocale()
  const [copied, setCopied] = useState(false)
  const [copying, setCopying] = useState(false)
  const [copyError, setCopyError] = useState<string | null>(null)
  const copyingRef = useRef(false)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(
    () => () => {
      if (timerRef.current) clearTimeout(timerRef.current)
    },
    [],
  )

  const handleCopy = async () => {
    if (copyingRef.current) return
    copyingRef.current = true
    setCopying(true)
    setCopied(false)
    setCopyError(null)
    if (timerRef.current) clearTimeout(timerRef.current)
    try {
      await copyTextToClipboard(code)
      setCopied(true)
      timerRef.current = setTimeout(() => {
        setCopied(false)
        timerRef.current = null
      }, 2000)
    } catch (error) {
      setCopyError(tr('复制失败：{message}').replace('{message}', clipboardErrorMessage(error)))
    } finally {
      copyingRef.current = false
      setCopying(false)
    }
  }

  return (
    <div className="codebox">
      <div>
        <div>
          <Code2 size={15} />
          <span>{language || 'text'}</span>
        </div>
        <button
          onClick={handleCopy}
          disabled={copying}
          title={copying ? tr('正在复制代码') : tr('复制全部代码')}
        >
          {copying ? (
            <span role="status">{tr('复制中…')}</span>
          ) : copied ? (
            <>
              <Check size={14} />
              <span role="status">{tr('已复制')}</span>
            </>
          ) : (
            <>
              <Copy size={14} />
              <span>{tr('复制')}</span>
            </>
          )}
        </button>
      </div>
      {copyError && <div role="alert">{copyError}</div>}

      <div>
        <pre>
          <code>{code}</code>
        </pre>
      </div>
    </div>
  )
}
