// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { api, cache, type Material } from '../api'
import { chooseLanguage } from '../locale'
import { ReadActions } from './ReadActions'
import { highlight, ReadingLayers, selectionSpan, usePassages } from './ReadingLayers'

beforeEach(() => chooseLanguage('zh-CN'))
afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})
it('keeps repeated selections and Unicode positions stable across existing marks', () => {
  const text = '甲🌸乙 甲🌸乙'
  const paper = document.createElement('p')
  const initial = document.createElement('mark')
  initial.append('甲🌸乙')
  const second = document.createTextNode(' 甲🌸乙')
  paper.append(initial, second)
  const range = document.createRange()
  range.setStart(second, 1)
  range.setEnd(second, 5)
  const found = selectionSpan(range, paper, text, 3)
  expect(found).toEqual({ start: 4, end: 7, quote: '甲🌸乙', page: 3 })
  const { container } = render(
    <p>
      {highlight(
        text,
        [
          { page: 3, start: 0, end: 3, quote: '甲🌸乙' },
          { page: 3, start: 1, end: 4, quote: '不是此页原句' },
        ],
        found,
      )}
    </p>,
  )
  expect(container.textContent).toBe(text)
  expect(container.querySelectorAll('mark')).toHaveLength(2)
  expect(container.querySelector('mark[data-focus=true]')?.textContent).toBe('甲🌸乙')
})
it.each([
  {
    language: 'zh-CN',
    contents: '目录与纸面页码',
    passages: '划线与连页批注',
    correction: '校订文字层',
    filter: '查本组标题、页码或正文首行',
    next: '后 80 页',
    printed: '3 · 印刷 iv',
    corrected: 'Chapter A · 校订',
    original: '查看原版第 3 页',
    ocrLanguage: '识别语言',
    ocrOptions: ['简体中文和英文', '简体中文', '英文', '日本語', '日本語と英語'],
    caption: '第 3 页，共 1 页。识别与校订均在本机完成。先对照原图，另存后再决定是否允许研究。',
  },
  {
    language: 'en',
    contents: 'Contents and printed page numbers',
    passages: 'Highlights and cross-page annotations',
    correction: 'Correct text layer',
    filter: 'Find a heading, page number or first line in this group',
    next: 'Next 80 pages',
    printed: '3 · Printed iv',
    corrected: 'Chapter A · Corrected',
    original: 'View original page 3',
    ocrLanguage: 'OCR language',
    ocrOptions: ['Simplified Chinese and English', 'Simplified Chinese', 'English', 'Japanese', 'Japanese and English'],
    caption: 'Page 3 of 1. Recognition and correction run on this device. Check the page image before saving a separate edition and deciding whether to allow research.',
  },
  {
    language: 'ja',
    contents: '目次と印刷ページ番号',
    passages: '傍線とページをまたぐ注釈',
    correction: '文字層を校正',
    filter: 'このグループの見出し、ページ番号、本文の1行目を検索',
    next: '次の80ページ',
    printed: '3 · 印刷 iv',
    corrected: 'Chapter A · 校正済み',
    original: '元の3ページを表示',
    ocrLanguage: '認識言語',
    ocrOptions: ['簡体中国語と英語', '簡体中国語', '英語', '日本語', '日本語と英語'],
    caption: '全1ページ中の3ページです。認識と校正は端末内で行います。原画像を確認し、別版として保存した後に調査への使用を許可するか決めてください。',
  },
] as const)(
  'renders contents, annotations and OCR controls in $language without changing OCR values',
  async ({ language, contents, passages, correction, filter, next, printed, corrected, original, ocrLanguage, ocrOptions, caption }) => {
    chooseLanguage(language)
    const doc: Material = { id: 'doc-a', name: 'Source A', kind: 'pdf', pages: 81, size: 100 }
    vi.spyOn(api, 'get').mockResolvedValue({
      pages: [{ page: 3, label: 'iv', heading: 'Chapter A', lead: 'First line', corrected: true, base: 'Source text' }],
      next: 81,
      ocr: true,
      ocrLanguages: ['jpn', 'eng'],
      imageId: 'image-a',
      sourceId: doc.id,
    })
    function Layers() {
      const marks = usePassages(doc.id, 3)
      return (
        <ReadingLayers
          w="workspace-a"
          doc={doc}
          page={3}
          go={vi.fn()}
          text="Source text"
          choose={vi.fn()}
          notice={vi.fn()}
          read={vi.fn()}
          marks={marks}
        />
      )
    }
    render(
      <QueryClientProvider client={cache}>
        <Layers />
      </QueryClientProvider>,
    )
    expect(screen.getByText(contents)).toBeTruthy()
    expect(screen.getByText(passages)).toBeTruthy()
    expect(await screen.findByText(correction)).toBeTruthy()
    expect(screen.getByPlaceholderText(filter)).toBeTruthy()
    expect(await screen.findByText(next)).toBeTruthy()
    expect(document.body.textContent).toContain(printed)
    expect(document.body.textContent).toContain(corrected)
    expect(screen.getByText(original)).toBeTruthy()
    expect(screen.getByText(caption)).toBeTruthy()
    const select = screen.getByLabelText(ocrLanguage) as HTMLSelectElement
    expect([...select.options].map((option) => option.textContent)).toEqual([...ocrOptions])
    expect([...select.options].map((option) => option.value)).toEqual([
      'chi_sim+eng',
      'chi_sim',
      'eng',
      'jpn',
      'jpn+eng',
    ])
  },
)

const canonicalLabels = ['快速了解', '梳理论证', '追问前提', '换角度', '对照', '转译', '重读', '继续提问']
const canonicalPrompts = [
  '概括本页回应的核心问题、结论和适用范围，逐项注明出处。',
  '以主张、前提、支持原句和推理缺口重建论证。',
  '指出本页没有明说的前提，说明哪些解释仍需额外证据。',
  '从材料未充分记录的人群或立场出发，提出另一种可检验的解释。',
  '对照两份材料的口径和结论，列出共同点、冲突及各自页码。',
  '将原文转述为现代汉语，保留关键术语和限定，列出有争议的译法和理由。',
  '重新核对上下文和页下注，列出足以改变先前判断的反例。',
  '从仍然缺少证据的内容中提炼一个可查证的问题，指出应当补查的线索。',
]

it.each([
  {
    language: 'zh-CN',
    method: '本页读法',
    labels: ['快速了解', '梳理论证', '追问前提', '换角度', '对照', '转译', '重读', '继续提问'],
    descriptions: canonicalPrompts,
    button: '用读法拟定研究计划',
    compare: '选择对照材料',
    page: '对照材料文件页',
    guidance: '新计划只带入上述页码，不含私人批注。核对计划并批准后才会调用模型。',
  },
  {
    language: 'en',
    method: 'Reading methods',
    labels: ['Overview', 'Reconstruct argument', 'Question assumptions', 'Change perspective', 'Compare', 'Paraphrase', 'Reread', 'Develop questions'],
    descriptions: [
      'Summarize the questions this page answers, its conclusions and scope, citing sources for each point.',
      'Reconstruct the argument using claims, premises, supporting quotations and gaps in reasoning.',
      'Identify assumptions left unstated on this page and explain which interpretations still need additional evidence.',
      'Starting from people or perspectives the material does not adequately document, propose another testable explanation.',
      'Compare the two materials’ framing and conclusions, listing agreements, conflicts and page numbers for each.',
      'Paraphrase the source in modern Chinese, preserving key terms and qualifications, and list contested translations with reasons.',
      'Recheck the context and footnotes, listing counterexamples that could change the earlier judgment.',
      'Formulate one verifiable question from content that still lacks evidence and identify clues to investigate.',
    ],
    button: 'Prepare a research plan with this reading method',
    compare: 'Comparison source',
    page: 'Comparison material file page',
    guidance: 'A new plan includes only the page numbers above, not private annotations. A model is called only after you review and approve the plan.',
  },
  {
    language: 'ja',
    method: 'このページの読み方',
    labels: ['概要をつかむ', '論証の再構成', '前提を問う', '視点を変える', '比較', '言い換え', '再読', '問いを広げる'],
    descriptions: [
      'このページが答える質問、結論、適用範囲を要約し、各項目に出典を明記してください。',
      '主張、前提、支持する原文、推論の欠落から論証を再構成してください。',
      'このページで明示されていない前提を指摘し、どの解釈に追加の根拠が必要かを説明してください。',
      '資料で十分に記録されていない人々や視点を出発点に、別の検証可能な説明を提案してください。',
      '2つの資料の表現と結論を比較し、一致点、対立点、それぞれのページ番号を列挙してください。',
      '原文を現代中国語に言い換え、重要な用語と限定を保ち、議論のある訳法と理由を列挙してください。',
      '文脈と脚注を再確認し、それまでの判断を変える可能性のある反例を列挙してください。',
      'まだ根拠が不足している内容から検証可能な質問を1つ作り、追加で調べる手がかりを示してください。',
    ],
    button: 'この読み方で調査計画を作成',
    compare: '比較資料を選択',
    page: '比較資料のファイルページ',
    guidance: '新しい計画には上記のページ番号のみを含め、個人の注釈は含めません。計画を確認して承認した後にのみモデルを呼び出します。',
  },
] as const)(
  'offers eight localized reading actions in $language while keeping canonical request prompts',
  ({ language, method, labels, descriptions, button, compare, page, guidance }) => {
    chooseLanguage(language)
    const doc = { id: 'a', name: '县志.pdf', kind: 'pdf', size: 88, pages: 12 }
    const start = vi.fn()
    render(
      <ReadActions
        start={start}
        doc={doc}
        page={3}
        documents={[doc, { ...doc, id: 'b' }, { ...doc, id: 'private', name: '仅本机.pdf' }]}
        blocked={['private']}
        runs={[]}
        openRun={() => {}}
        configured
      />,
    )
    expect(screen.getByText(guidance)).toBeTruthy()
    const selector = screen.getByLabelText(method) as HTMLSelectElement
    expect(selector.options.length).toBe(8)
    for (let n = 0; n < selector.options.length; n++) {
      expect(selector.options[n].textContent).toBe(labels[n])
      fireEvent.change(selector, { target: { value: String(n) } })
      expect(screen.getByText(descriptions[n])).toBeTruthy()
      if (labels[n] === labels[4]) {
        expect(screen.getByText(button).matches(':disabled')).toBe(true)
        expect(screen.queryByText(/仅本机.pdf/)).toBeNull()
        fireEvent.change(screen.getByLabelText(compare), { target: { value: 'b' } })
        fireEvent.change(screen.getByLabelText(page), { target: { value: '7' } })
      }
      fireEvent.click(screen.getByText(button))
      expect(start).toHaveBeenLastCalledWith(
        '【' + canonicalLabels[n] + '】' + canonicalPrompts[n],
        labels[n] === labels[4] ? { id: 'b', page: 7 } : undefined,
      )
    }
    expect(start).toHaveBeenCalledTimes(8)
  },
)
