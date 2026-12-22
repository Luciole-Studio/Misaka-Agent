import { tr, useLocale } from './locale'
import React, { Fragment } from 'react'
import Markdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import { CodeBlock } from './community/CodeBlock'
import { splitReference } from './api'
import 'katex/dist/katex.min.css'

type Props = { text: string; sources?: string[]; onRead?: (id: string, page: number) => void }
// Keep citation elements mounted during background refresh, panel and draft updates.
const ReferenceContext = React.createContext<Pick<Props, 'sources' | 'onRead'>>({})
function References({ children: nodes }: { children: React.ReactNode }) {
  useLocale()
  const { sources = [], onRead } = React.useContext(ReferenceContext)

  return React.Children.map(nodes, (child) =>
    typeof child !== 'string'
      ? child
      : splitReference(child, sources).map((p, i) =>
          typeof p === 'string' ? (
            <Fragment key={i}>{p}</Fragment>
          ) : (
            <button
              key={i}
              className="reference"
              title={tr('查看原文')}
              onClick={() => onRead?.(p.source, p.page)}
            >
              {tr('材料 {number} · 第 {page} 页')
                .replace('{number}', String(sources.indexOf(p.source) + 1))
                .replace('{page}', String(p.page))}
            </button>
          ),
        ),
  )
}
function TableFlow({ children }: { children?: React.ReactNode }) {
  useLocale()
  return (
    <div className="tableflow" tabIndex={0} aria-label={tr('可横向滚动的表格')}>
      <table>{children}</table>
    </div>
  )
}
const components: Components = {
  img: () => null,
  a: ({ href, children }) =>
    href && /^https?:\/\//i.test(href) ? (
      <a target="_blank" rel="noreferrer noopener" href={href}>
        {children}
      </a>
    ) : (
      <span>{children}</span>
    ),
  p: ({ children }) => (
    <p>
      <References>{children}</References>
    </p>
  ),
  strong: ({ children }) => (
    <strong>
      <References>{children}</References>
    </strong>
  ),
  li: ({ children }) => (
    <li>
      <References>{children}</References>
    </li>
  ),
  td: ({ children }) => (
    <td>
      <References>{children}</References>
    </td>
  ),
  table: TableFlow,
  pre: ({ children }) => {
    const block = React.isValidElement<{ className?: string; children?: string }>(children)
      ? children.props
      : null
    return block && typeof block.children === 'string' ? (
      <CodeBlock
        language={block.className?.replace(/^language-/, '') || 'text'}
        code={block.children.trimEnd()}
      />
    ) : (
      <pre>{children}</pre>
    )
  },
}
const Article = React.memo(function Article({ text }: { text: string }) {
  return (
    <div className="rich">
      <Markdown
        skipHtml
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[[rehypeKatex, { trust: false, maxExpand: 200, maxSize: 20 }]]}
        components={components}
      >
        {text}
      </Markdown>
    </div>
  )
})
export function RichText({ text, sources, onRead }: Props) {
  return (
    <ReferenceContext.Provider value={{ sources, onRead }}>
      <Article text={text} />
    </ReferenceContext.Provider>
  )
}
