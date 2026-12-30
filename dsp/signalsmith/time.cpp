// Exact duration after band-limited resampling. No sample-rate metadata tricks.
#include "signalsmith-stretch.h"
#include <algorithm>
#include <cmath>
#include <vector>

extern "C" __declspec(dllexport)
int stretch_time(const float *input, float *output, int n, int m, int block,
                 int hop, double ratio, double baseHz, int *latencies) noexcept {
    if (!input || !output || !latencies || n < 1 || n > 700000000 ||
        m < 1 || m > 1000000000 || block != 3840 || hop != 640 ||
        !std::isfinite(ratio) || ratio < .70 || ratio > 1.42 ||
        !std::isfinite(baseHz) || baseHz < 0 || baseHz >= 24000) return -1;
    try {
        signalsmith::stretch::SignalsmithStretch<double> fx(427);
        fx.configure(2,block,hop,false);
        // Spectral envelope moves inversely before resampling moves it back.
        if (baseHz > 0) {
            fx.setFormantBase(baseHz/48000.);
            fx.setFormantFactor(1./ratio,false);
        }
        int inLatency = latencies[0] = fx.inputLatency();
        int outLatency = latencies[1] = fx.outputLatency();
        std::vector<double> src[2], dst[2];
        for (int c=0; c<2; ++c) {
            src[c].resize(2*block);
            dst[c].resize(block);
            // resize() zero-initializes lookahead beyond a short input.
            for (int i=0; i<std::min(n,inLatency); ++i) src[c][i] = input[2*i+c];
        }
        // Start at input sample zero. Supply lookahead but discard the delayed
        // output. Round global frame positions rather than accumulating errors.
        fx.seek(src, inLatency, 1./ratio);
        int posIn = inLatency;
        for (int pos=0; pos<m+outLatency; pos+=block) {
            int count = std::min(block, m+outLatency-pos);
            int end = inLatency + int(std::round((pos+count)/ratio));
            int length = end - posIn;
            for (int i=0; i<length; ++i) {
                for (int c=0; c<2; ++c) {
                    src[c][i] = posIn+i < n ? input[2*(posIn+i)+c] : 0.;
                }
            }
            fx.process(src, length, dst, count);
            for (int i=std::max(0,outLatency-pos); i<count; ++i) {
                for (int c=0; c<2; ++c) {
                    output[2*(pos+i-outLatency)+c] = static_cast<float>(dst[c][i]);
                }
            }
            posIn = end;
        }
        return 0;
    } catch (...) {
        return -2;
    }
}
