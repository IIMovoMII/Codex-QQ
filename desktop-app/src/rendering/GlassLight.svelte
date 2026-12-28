<script lang="ts">
  import { glassRenderer } from './glass';

  let { dark, enabled }: { dark: boolean; enabled: boolean } = $props();
  let canvas: HTMLCanvasElement;
  $effect(() => {
    if (canvas && enabled) return glassRenderer(canvas, dark);
  });
</script>

<canvas bind:this={canvas} class="glass-light" aria-hidden="true" hidden={!enabled}></canvas>
