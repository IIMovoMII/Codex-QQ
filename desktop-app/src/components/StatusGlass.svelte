<script lang="ts">
  import Icon from './Icon.svelte';
  import { app } from '../app/state.svelte';
  import { capabilities, type Condition } from '../app/capabilities';

  const link = $derived(capabilities(app.snapshot, app.loaded));
</script>

{#snippet endpoint(page: 'codex' | 'qq', name: string, icon: string, condition: Condition)}
  <button class="endpoint {page}" aria-label={name} onclick={() => app.navigate(page)}>
    <span class="tile"><Icon name={icon} size={29} stroke={1.9}/></span>
    <span class="caption">
      <strong>{name}<Icon name="right" size={14}/></strong>
      <span class="small muted"><i class="status-dot {condition.tone}"></i>{condition.label}</span>
    </span>
  </button>
{/snippet}

<div class="bridge" aria-label="提醒与引用回复" role="group">
  {@render endpoint('codex', 'Codex 连接', 'code', link.codex)}
  <div class="directions">
    <div class="path {link.push.tone}">
      <span><Icon name="bell" size={15}/>任务提醒 <b>{link.push.label}</b></span>
      <i></i>
    </div>
    <div class="path reverse {link.reply.tone}">
      <i></i>
      <span><Icon name="message" size={15}/>引用回复 <b>{link.reply.label}</b></span>
    </div>
  </div>
  {@render endpoint('qq', 'QQ 机器人', 'bot', link.qq)}
</div>

<style>
  .bridge { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 8px; }
  .endpoint { display: flex; align-items: center; gap: 13px; padding: 10px 14px; border: 0; border-radius: 20px; background: transparent; text-align: left; transition: background 160ms; }
  .endpoint:hover { background: var(--surface); }
  .tile { display: grid; place-items: center; width: 57px; aspect-ratio: 1; color: white; border-radius: 18px; background: linear-gradient(145deg,#b6abff,#7462e4 82%); box-shadow: inset 0 2px 2px rgb(255 255 255 / 51%), 0 5px 14px rgb(70 69 190 / 18%); }
  .qq .tile { background: linear-gradient(150deg, #5bdfe4, #0176e9 82%); }
  .caption { display: grid; gap: 5px; }
  .caption > * { display: flex; align-items: center; gap: 5px; }
  .caption strong { font-size: 16px; }
  .caption .small { padding-left: 3px; gap: 9px; }
  .directions { display: grid; gap: 15px; }
  .path { display: grid; gap: 8px; --track: currentColor; }
  .path.success { --track: var(--blue); }
  .reverse.success { --track: #18b398; }
  .path span { display: flex; align-items: center; justify-content: center; gap: 6px; font-size: 14px; color: var(--ink-soft); }
  .path b { font-weight: 600; color: var(--muted); font-size: 13px; }
  .success b { color: var(--success); }
  .danger b { color: var(--danger); }
  .warning b { color: var(--warning); }
  .path i { display: block; position: relative; border-top: 2px dashed currentColor; opacity: .68; color: var(--track); }
  .path.success i { border: none; height: 2px; background: linear-gradient(to right, transparent, var(--track) 75%); opacity: 1; }
  .path i::after { position: absolute; content: ""; width: 7px; height: 7px; right: 1px; top: -5px; border: solid currentColor; border-width: 2px 2px 0 0; transform: rotate(45deg); }
  .path.success i::after { top: -3.5px; }
  .reverse i { transform: rotate(180deg); }
  @media (max-width: 1040px) {
    .endpoint { gap: 9px; padding-inline: 6px; }
    .tile { width: 47px; border-radius: 15px; }
    .caption strong { font-size: 14px; }
  }
  @media (max-width: 700px) {
    .endpoint { flex-direction: column; padding: 3px 0; gap: 5px; }
    .caption { gap: 1px; justify-items: center; }
    .caption strong { font-size: 13px; }
    .caption strong :global(svg), .path span :global(svg) { display: none; }
    .tile { width: 40px; border-radius: 13px; }
    .tile :global(svg) { width: 23px; }
    .path span, .path b { font-size: 12px; }
    .path span { flex-wrap: wrap; gap: 0 4px; }
  }
  @media (max-width: 375px) { .path span { flex-direction: column; } .caption strong { font-size: 12px; } }
</style>
