(() => {
  "use strict";
  // The standalone file has one stereo path to the browser's default output.
  window.MingChangRouting = ({getContext, pause, notice}) => {
    const $ = id => document.getElementById(id);
    let graph = null, volume = 1;

    function close() {
      if (!graph) return;
      const {ctx, bus, splitter, meters, onError} = graph;
      graph = null;
      ctx.removeEventListener?.("error", onError);
      for (const node of [bus, splitter, ...meters]) node.disconnect();
    }

    function connect(ctx) {
      if (graph?.ctx === ctx) return graph.bus;
      close();
      const bus = ctx.createGain();
      bus.channelCount = 2;
      bus.channelCountMode = "explicit";
      bus.gain.value = volume;
      const splitter = ctx.createChannelSplitter(2);
      const meters = [ctx.createAnalyser(), ctx.createAnalyser()];
      // Analyser outputs stay disconnected. Only the master bus is audible.
      bus.connect(splitter);
      meters.forEach((meter, i) => {
        meter.fftSize = 2048;
        splitter.connect(meter, i);
      });
      const onError = () => {
        if (graph?.ctx !== ctx) return;
        pause();
        notice("浏览器音频输出中断，请再次点击播放。");
      };
      const samples = new Float32Array(meters[0].fftSize);
      bus.connect(ctx.destination);
      graph = {ctx, bus, splitter, meters, samples, onError};
      ctx.addEventListener?.("error", onError);
      return bus;
    }

    function prepare() {
      connect(getContext());
      notice("");
    }

    function status() {
      const peaks = [0, 0];
      if (graph?.ctx.state === "running" && volume > 0) {
        const {meters, samples} = graph;
        meters.forEach((meter, i) => {
          meter.getFloatTimeDomainData(samples);
          let peak = 0;
          for (const sample of samples) peak = Math.max(peak, Math.abs(sample));
          peaks[i] = Number.isFinite(peak) ? Math.min(1, peak) : 0;
        });
      }
      return {output_id:"default", left:1, right:2, peaks};
    }

    function render(peaks = status().peaks) {
      ["levelL", "levelR"].forEach((id, i) => {
        const meter = $(id), db = 20 * Math.log10(peaks[i]);
        meter.style.setProperty("--blank", Math.min(100, -db / 60 * 100) + "%");
        meter.title = (peaks[i] > 0 ? db.toFixed(1) : "−∞") + " dBFS";
      });
    }

    function bind() {
      const slider = $("outputVolume");
      slider.oninput = () => {
        const value = Math.round(Math.max(0, Math.min(100, Number(slider.value))));
        if (!Number.isFinite(value)) return;
        volume = value / 100;
        slider.style.setProperty("--value", value + "%");
        $("outputVolumeValue").textContent = value + "%";
        if (graph) {
          const gain = graph.bus.gain, time = graph.ctx.currentTime;
          gain.cancelScheduledValues(time);
          gain.setTargetAtTime(volume, time, .008);
        }
        render();
      };
      slider.oninput();
    }

    return {bind, connect, prepare, status, render, close};
  };
})();
