import { useLocale } from './locale'

export function useWords() {
  const language = useLocale()
  return (zh: string, en: string, ja: string) => (language === 'ja' ? ja : language === 'en' ? en : zh)
}
