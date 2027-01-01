import type { QualityProfile } from "../lib/arr";
import type { DownloadPreset, PresetOptions } from "../lib/useDownloadPreset";

function qualityName(p: QualityProfile) {
  const levels = [...new Set(p.resolutions.map(r => r === 2160 ? "4K" : r < 720 ? "SD" : r + "p"))];
  const tier = levels.join(" / ");
  return !tier || p.name.toLowerCase().includes(tier.toLowerCase()) ? p.name : tier + " · " + p.name;
}

function Languages({ choices }: { choices: string[] }) {
  const common = ["English", "Japanese", "Spanish"].filter(s => choices.includes(s));
  const options = (names: string[]) => names.map(lang => <option key={lang}>{lang}</option>);
  return choices.length > 10 && common.length ? <>
    <optgroup label="Quick picks">{options(common)}</optgroup>
    <optgroup label="Other languages">{options(choices.filter(s => !common.includes(s)))}</optgroup>
  </> : options(choices);
}

export function PresetFields({ options, preset, disabled, reset, manual = true }: {
  options: PresetOptions; preset: DownloadPreset; disabled: boolean; reset: () => void; manual?: boolean;
}) {
  const { profiles, languages } = options;
  const profile = profiles.find(p => p.id === preset.quality);
  return <>
    <label>Quality
      <select value={profile?.id ?? 0} disabled={disabled} onChange={e => {
        preset.change({ quality: Number(e.target.value) }); reset();
      }}>
        {!profile && <option value={0}>Choose a profile</option>}
        {profiles.map(p => <option key={p.id} value={p.id}>{qualityName(p)}</option>)}
      </select>
    </label>
    <label>Audio language
      <select value={preset.audio} disabled={disabled} onChange={e => { preset.change({ audio: e.target.value }); reset(); }}>
        <option value="">{manual ? "Any approved audio" : profile?.language ? "Profile · " + profile.language : "Profile default"}</option>
        <Languages choices={languages} />
      </select>
    </label>
    <label>Subtitles
      <select value={preset.subtitles} disabled={disabled} onChange={e => { preset.change({ subtitles: e.target.value }); reset(); }}>
        <option value="">No preference</option>
        <Languages choices={languages} />
      </select>
    </label>
  </>;
}
