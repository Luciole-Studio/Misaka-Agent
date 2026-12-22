import { Languages } from 'lucide-react'
import { useLocale, tr, preference, chooseLanguage } from './locale'
export function LanguagePicker() {
  useLocale()
  return (
    <label className="language-choice" title="简体中文 · 日本語 · English">
      <Languages size={16} />
      <select
        aria-label="语言 / Language / 言語"
        value={preference()}
        onChange={(e) => chooseLanguage(e.target.value)}
      >
        <option value="system">{tr('跟随系统')}</option>
        <option value="zh-CN">简体中文</option>
        <option value="ja">日本語</option>
        <option value="en">English</option>
      </select>
    </label>
  )
}
