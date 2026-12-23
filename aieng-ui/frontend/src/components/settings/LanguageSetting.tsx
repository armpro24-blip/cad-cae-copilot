import { useI18n, type Language } from "../../i18n";

export function LanguageSetting() {
  const { language, setLanguage } = useI18n();
  return (
    <section className="drawer-section">
      <label className="form-field">
        <span>Language</span>
        <select value={language} onChange={(event) => setLanguage(event.target.value as Language)}>
          <option value="en">English</option>
          <option value="zh-CN">Chinese (Simplified)</option>
        </select>
      </label>
    </section>
  );
}
