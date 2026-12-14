// Global optimisation of a forward-tracked sequence on the GPU (see improve.hpp).
// Port of Program.Improvement, GlobalOptimizer, OverallTransformDistSmoothWeights,
// MaxDistSmoothWeights and Filter from the C# tracker. All frames' grids and
// center positions stay on the GPU; one energy evaluation runs, for every frame,
// the ARAP fit from the previous and from the next frame, the nearest-center
// assignment and a kernel that forms the gradient and sums the energy.

#include "improve.hpp"
#include "tracker_common.cuh"

#include <thrust/execution_policy.h>
#include <thrust/scan.h>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <numeric>

namespace arapcuda {
namespace {

// Per-frame energy terms of GlobalOptimizer.Energy, and the gradient of
// GlobalOptimizer.Mix: g = (apply_lloyd * lloyd + apply_smooth * fw) + apply_smooth * bw.
// fw / bw are null at the first / last frame (zero there). A center without
// cells gets apply_smooth * (fw + bw) here; the host adds its Lloyd part.
__global__ void gradEnergyKernel(int n, const float4* cur, const int* counts, const double* sums,
                                 const float4* fw, const float4* bw, float wL, float wS,
                                 float4* grad, double* energy, int frame, int* orphanCount, int* orphans, int* nonFinite)
{
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    double eL = 0, eS = 0;
    if (i < n)
    {
        float4 zero = make_float4(0, 0, 0, 0);
        float4 f = fw ? fw[i] : zero, b = bw ? bw[i] : zero, l;
        float4 sf = make_float4(wS * f.x, wS * f.y, wS * f.z, wS * f.w);
        float4 sb = make_float4(wS * b.x, wS * b.y, wS * b.z, wS * b.w);
        float4 g;
        if (lloydOffset(counts, sums, i, cur[i], 1.0f, l))
        {
            float4 sl = make_float4(wL * l.x, wL * l.y, wL * l.z, wL * l.w);
            g = add(add(sl, sf), sb);
            eL = wL * lengthSquared(l);
        }
        else
        {
            g = add(sf, sb);
            orphans[atomicAdd(orphanCount, 1)] = frame * n + i;
        }
        float mB = wS * (lengthSquared(f) + lengthSquared(b));
        eS = mB;
        if (!isfinite(lengthSquared(g)) || !isfinite(mB))
            atomicOr(nonFinite, 1);
        grad[i] = g;
    }
    // block sum, one atomic per block
    __shared__ double sL[8], sS[8];
    eL = warpAllSum(eL);
    eS = warpAllSum(eS);
    int warp = threadIdx.x / 32, lane = threadIdx.x & 31;
    if (lane == 0)
    {
        sL[warp] = eL;
        sS[warp] = eS;
    }
    __syncthreads();
    if (threadIdx.x == 0)
    {
        double a = 0, c = 0;
        for (int w = 0; w < (int)(blockDim.x / 32); w++)
        {
            a += sL[w];
            c += sS[w];
        }
        atomicAdd(&energy[2 * frame], a);
        atomicAdd(&energy[2 * frame + 1], c);
    }
}

// candidate = 1 * pc + lambda * grad (GlobalOptimizer.Mix)
__global__ void candidateKernel(size_t total, const float4* pts, const float4* grad, float lambda, float4* out)
{
    size_t k = (size_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (k >= total)
        return;
    float4 p = pts[k], g = grad[k];
    out[k] = make_float4(1.0f * p.x + lambda * g.x, 1.0f * p.y + lambda * g.y, 1.0f * p.z + lambda * g.z,
                         1.0f * p.w + lambda * g.w);
}

// Stats.Irregularity: smallest summed squared distance to another trajectory
__global__ void irregularityKernel(int n, int frames, const float4* pts, float* out)
{
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n)
        return;
    float best = FLT_MAX;
    for (int j = 0; j < n; j++)
    {
        if (j == i)
            continue;
        float d = 0;
        for (int f = 0; f < frames; f++)
            d += lengthSquared(sub(pts[(size_t)f * n + i], pts[(size_t)f * n + j]));
        if (d < best)
            best = d;
    }
    out[i] = best;
}

// Array.Sort(keys, items, comparer) of .NET (ArraySortHelperPaired.IntrospectiveSort),
// used by Stats.IrregularitySorted with a descending comparer. It is not stable, and
// centers that are each other's nearest trajectory have exactly equal irregularity, so
// the order of ties decides which of them GlobalOptimizer.Filter removes; reproducing
// the algorithm reproduces that choice.
struct DotNetSort
{
    float* k;
    int* v;
    static int compare(float a, float b) { return b < a ? -1 : (b > a ? 1 : 0); }   // invCmp: b.CompareTo(a)
    void swap(int i, int j)
    {
        std::swap(k[i], k[j]);
        std::swap(v[i], v[j]);
    }
    void swapIfGreater(int i, int j)
    {
        if (compare(k[i], k[j]) > 0)
            swap(i, j);
    }
    void insertion(int lo, int n)
    {
        for (int i = 0; i < n - 1; i++)
        {
            float t = k[lo + i + 1];
            int tv = v[lo + i + 1];
            int j = i;
            while (j >= 0 && compare(t, k[lo + j]) < 0)
            {
                k[lo + j + 1] = k[lo + j];
                v[lo + j + 1] = v[lo + j];
                j--;
            }
            k[lo + j + 1] = t;
            v[lo + j + 1] = tv;
        }
    }
    void downHeap(int lo, int i, int n)
    {
        float d = k[lo + i - 1];
        int dv = v[lo + i - 1];
        while (i <= n >> 1)
        {
            int child = 2 * i;
            if (child < n && compare(k[lo + child - 1], k[lo + child]) < 0)
                child++;
            if (!(compare(d, k[lo + child - 1]) < 0))
                break;
            k[lo + i - 1] = k[lo + child - 1];
            v[lo + i - 1] = v[lo + child - 1];
            i = child;
        }
        k[lo + i - 1] = d;
        v[lo + i - 1] = dv;
    }
    void heap(int lo, int n)
    {
        for (int i = n >> 1; i >= 1; i--)
            downHeap(lo, i, n);
        for (int i = n; i > 1; i--)
        {
            swap(lo, lo + i - 1);
            downHeap(lo, 1, i - 1);
        }
    }
    int partition(int lo, int n)
    {
        int hi = n - 1, middle = hi >> 1;
        swapIfGreater(lo, lo + middle);
        swapIfGreater(lo, lo + hi);
        swapIfGreater(lo + middle, lo + hi);
        float pivot = k[lo + middle];
        swap(lo + middle, lo + hi - 1);
        int left = 0, right = hi - 1;
        while (left < right)
        {
            while (left < hi - 1 && compare(k[lo + ++left], pivot) < 0) {}
            while (right > 0 && compare(pivot, k[lo + --right]) < 0) {}
            if (left >= right)
                break;
            swap(lo + left, lo + right);
        }
        if (left != hi - 1)
            swap(lo + left, lo + hi - 1);
        return left;
    }
    void intro(int lo, int n, int depth)
    {
        while (n > 1)
        {
            if (n <= 16)
            {
                if (n == 2)
                {
                    swapIfGreater(lo, lo + 1);
                    return;
                }
                if (n == 3)
                {
                    swapIfGreater(lo, lo + 1);
                    swapIfGreater(lo, lo + 2);
                    swapIfGreater(lo + 1, lo + 2);
                    return;
                }
                insertion(lo, n);
                return;
            }
            if (depth == 0)
            {
                heap(lo, n);
                return;
            }
            depth--;
            int p = partition(lo, n);
            intro(lo + p + 1, n - (p + 1), depth);
            n = p;
        }
    }
    void sort(int n)
    {
        if (n > 1)
        {
            int log2 = 31 - __builtin_clz((unsigned)n);
            intro(0, n, 2 * (log2 + 1));
        }
    }
};

class Improver
{
public:
    Improver(const std::vector<MeshView>& meshes, const float* centers, int n, const ImproveParams& params)
        : p(params), F((int)meshes.size()), n(n), start(params.first_frame_fixed ? 1 : 0)
    {
        if (F < 2 || n < 2)
            throw std::invalid_argument("arapcuda: improve needs at least 2 frames and 2 centers");
        if (p.filter_count < 0 || p.filter_count >= n || p.rounds < 0 || p.max_iterations < 0)
            throw std::invalid_argument("arapcuda: invalid improve parameters");
        if ((size_t)p.filter_count * p.rounds >= (size_t)n)
            throw std::invalid_argument("arapcuda: filter_count * rounds must be below the number of centers");
        if (!(p.smooth_sigma > 0) || !(p.smooth_sigma2 > 0))
            throw std::invalid_argument("arapcuda: sigmas must be positive");
        // Config.loadConfigXML
        k0 = (float)(std::log(0.5) / -(p.smooth_sigma * p.smooth_sigma));
        kMax = (float)(std::log(0.5) / -(p.smooth_sigma2 * p.smooth_sigma2));

        CU(cudaSetDevice(p.device));
        for (const MeshView& m : meshes)
            grids.push_back(voxelize(m, p.grid_resolution));

        size_t total = (size_t)F * n, nn = (size_t)n * n;
        std::vector<float4> host(total);
        for (size_t k = 0; k < total; k++)
            host[k] = make_float4(centers[3 * k], centers[3 * k + 1], centers[3 * k + 2], 0.0f);
        dP.upload(host.data(), total);
        dC.resize(total); dG.resize(total); dGC.resize(total);
        CU(cudaMemset(dG.get(), 0, total * sizeof(float4)));   // frame 0 stays zero if it is fixed
        CU(cudaMemset(dGC.get(), 0, total * sizeof(float4)));
        dFw.resize(n); dBw.resize(n);
        dTf.resize(12 * (size_t)n);
        dW0.resize(nn); dW.resize(nn); dMaxSp.resize(nn); dMaxTf.resize(nn);
        dCenters.resize(13 * (size_t)n);
        dRowPtr0.resize(n + 1); dCols0.resize(nn); dRowPtr.resize(n + 1); dCols.resize(nn);
        dCounts.resize(n); dIrr.resize(n);
        dOrphans.resize(total); dFlags.resize(2);   // orphan count, non-finite
        dEnergy.resize(2 * (size_t)F);

        kept.resize(n);
        std::iota(kept.begin(), kept.end(), 0);
    }

    ImproveResult run()
    {
        auto t0 = std::chrono::steady_clock::now();
        ImproveResult res;
        for (int r = 0; r < p.rounds; r++)
        {
            auto tr = std::chrono::steady_clock::now();
            ImproveRound round;
            weights();
            filter(round.removed);
            optimize(round);
            round.seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - tr).count();
            res.rounds.push_back(round);
        }
        if (p.rounds == 0)
            weights();   // transforms below need an affinity

        res.frames = F;
        res.centers = n;
        res.kept = kept;
        std::vector<float4> host((size_t)F * n);
        dP.download(host.data(), host.size());
        res.positions.resize(3 * host.size());
        for (size_t k = 0; k < host.size(); k++)
        {
            res.positions[3 * k] = host[k].x;
            res.positions[3 * k + 1] = host[k].y;
            res.positions[3 * k + 2] = host[k].z;
        }
        // Program.Improvement: ARAP.GetTransform(pc[i - 1], pc[i], j, weights) for every frame i > 0
        res.transforms.assign(12 * (size_t)F * n, 0.0f);
        for (int i = 0; i < n; i++)
            for (int k = 0; k < 3; k++)
                res.transforms[12 * (size_t)i + 4 * k] = 1.0f;
        for (int f = 1; f < F; f++)
        {
            arap(dRowPtr, dCols, dW, dP.get() + (size_t)(f - 1) * n, dP.get() + (size_t)f * n, dFw.get());
            dTf.download(res.transforms.data() + 12 * (size_t)f * n, 12 * (size_t)n);
        }
        res.seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        return res;
    }

private:
    ImproveParams p;
    int F, n, start;
    float k0, kMax;
    bool debug = std::getenv("ARAPCUDA_DEBUG") != nullptr;
    std::vector<std::unique_ptr<Grid>> grids;
    std::vector<int> kept;

    DeviceArray<float4> dP, dC, dG, dGC, dFw, dBw;
    DeviceArray<float> dTf, dW0, dW, dMaxSp, dMaxTf, dCenters, dIrr;
    DeviceArray<int> dRowPtr0, dCols0, dRowPtr, dCols, dCounts, dOrphans, dFlags;
    DeviceArray<double> dEnergy;

    // SmoothWeights.Cutoff: neighbours with affinity > cutoff, as CSR in increasing index order
    void neighbours(const DeviceArray<float>& W, DeviceArray<int>& rowPtr, DeviceArray<int>& cols)
    {
        neighbourCountKernel<<<n, 256>>>(n, W.get(), p.arap_cutoff, rowPtr.get());
        CU(cudaGetLastError());
        CU(cudaMemsetAsync(rowPtr.get() + n, 0, sizeof(int)));
        thrust::exclusive_scan(thrust::device, rowPtr.get(), rowPtr.get() + n + 1, rowPtr.get());
        neighbourFillKernel<<<n, 32>>>(n, W.get(), p.arap_cutoff, rowPtr.get(), cols.get());
        CU(cudaGetLastError());
    }

    // ARAP.ARAPGradient / GetTransform for all centers: prediction offsets into out, transforms into dTf
    void arap(const DeviceArray<int>& rowPtr, const DeviceArray<int>& cols, const DeviceArray<float>& W,
              const float4* prev, const float4* cur, float4* out)
    {
        arapKernel<<<blocksFor(n * 32, 128), 128>>>(n, rowPtr.get(), cols.get(), W.get(), prev, cur, out, dTf.get());
        CU(cudaGetLastError());
    }

    arap::AssignResult assign(int f, const float4* pts, bool second)
    {
        arap::AssignResult r;
        checkNative(arap::assignDevice(grids[f]->native, pts, n, second, &r));
        return r;
    }

    // OverallTransformDistSmoothWeights(pc, k0, kMax, cutoff) + UpdateFull(pc, vg) + Cutoff(cutoff)
    void weights()
    {
        // MaxDistSmoothWeights.UpdateFull: largest squared distance over all frames
        dim3 block(32, 8);
        for (int f = 0; f < F; f++)
        {
            spatialMaxKernel<<<pairGrid(n, block), block>>>(n, dP.get() + (size_t)f * n, dMaxSp.get(), f == 0);
            CU(cudaGetLastError());
        }
        unsigned pairBlocks = (unsigned)(((size_t)n * n + 255) / 256);
        affinityKernel<<<pairBlocks, 256>>>(n, dMaxSp.get(), dMaxTf.get(), k0, 0.0f, dW0.get(), true);
        CU(cudaGetLastError());
        neighbours(dW0, dRowPtr0, dCols0);

        // GetDistances: largest transform distance over frames 1..F-1, motions fitted with the initial affinity
        CU(cudaMemset(dMaxTf.get(), 0, (size_t)n * n * sizeof(float)));
        for (int f = 1; f < F; f++)
        {
            const float4* cur = dP.get() + (size_t)f * n;
            arap(dRowPtr0, dCols0, dW0, dP.get() + (size_t)(f - 1) * n, cur, dFw.get());
            arap::AssignResult r = assign(f, cur, true);
            momentsKernel<<<blocksFor(n), 256>>>(n, cur, r.counts, r.sums, r.second, dCounts.get(), dCenters.get());
            CU(cudaGetLastError());
            transformMaxKernel<<<pairGrid(n, block), block>>>(n, dCounts.get(), dCenters.get(), dTf.get(), dMaxTf.get());
            CU(cudaGetLastError());
        }
        // UpdateFromDistances(max, kMax): (float)Math.Exp(-kMax * d)
        affinityKernel<<<pairBlocks, 256>>>(n, dMaxTf.get(), dMaxTf.get(), kMax, 0.0f, dW.get(), true);
        CU(cudaGetLastError());
        neighbours(dW, dRowPtr, dCols);
        if (const char* path = std::getenv("ARAPCUDA_DEBUG_WEIGHTS"))   // SmoothWeights.Export layout
        {
            std::vector<float> W((size_t)n * n);
            dW.download(W.data(), W.size());
            if (FILE* fp = std::fopen(path, "wb"))
            {
                std::fwrite(&n, sizeof(int), 1, fp);
                std::fwrite(W.data(), sizeof(float), W.size(), fp);
                std::fclose(fp);
            }
        }
    }

    // GlobalOptimizer.Filter: drop the filter_count most irregular centers from the positions and the affinity
    void filter(std::vector<int>& removed)
    {
        if (p.filter_count == 0)
            return;
        irregularityKernel<<<blocksFor(n, 128), 128>>>(n, F, dP.get(), dIrr.get());
        CU(cudaGetLastError());
        std::vector<float> irr(n);
        dIrr.download(irr.data(), n);
        std::vector<int> order(n);
        std::iota(order.begin(), order.end(), 0);
        DotNetSort{ irr.data(), order.data() }.sort(n);   // Stats.IrregularitySorted
        if (debug)
            for (int k = 0; k < p.filter_count; k++)
                fprintf(stderr, "[arapcuda improve] remove %d - %.9g\n", order[k], irr[k]);

        std::vector<char> drop(n, 0);
        for (int k = 0; k < p.filter_count; k++)
        {
            drop[order[k]] = 1;
            removed.push_back(kept[order[k]]);
        }
        std::vector<int> map(n, -1), keep;
        for (int i = 0; i < n; i++)
            if (!drop[i])
            {
                map[i] = (int)keep.size();
                keep.push_back(i);
            }
        int m = (int)keep.size();

        std::vector<float4> pts((size_t)F * n), outPts((size_t)F * m);
        dP.download(pts.data(), pts.size());
        for (int f = 0; f < F; f++)
            for (int k = 0; k < m; k++)
                outPts[(size_t)f * m + k] = pts[(size_t)f * n + keep[k]];
        std::vector<float> W((size_t)n * n), outW((size_t)m * m);
        dW.download(W.data(), W.size());
        for (int a = 0; a < m; a++)
            for (int b = 0; b < m; b++)
                outW[(size_t)a * m + b] = W[(size_t)keep[a] * n + keep[b]];
        std::vector<int> outKept(m);
        for (int k = 0; k < m; k++)
            outKept[k] = kept[keep[k]];

        n = m;
        kept = outKept;
        dP.upload(outPts.data(), outPts.size());
        dW.upload(outW.data(), outW.size());
        // Filter.FilterWeights keeps the surviving neighbours in order: the same as a new cutoff
        neighbours(dW, dRowPtr, dCols);
        CU(cudaMemset(dG.get(), 0, (size_t)F * n * sizeof(float4)));
        CU(cudaMemset(dGC.get(), 0, (size_t)F * n * sizeof(float4)));
    }

    // GlobalOptimizer.GetGradient + Energy for every frame from start: gradient into grad, returns E
    double evaluate(const float4* pts, float4* grad)
    {
        CU(cudaMemsetAsync(dEnergy.get(), 0, 2 * (size_t)F * sizeof(double)));
        CU(cudaMemsetAsync(dFlags.get(), 0, 2 * sizeof(int)));
        const float wL = p.apply_lloyd, wS = p.apply_smooth;
        for (int f = start; f < F; f++)
        {
            const float4* cur = pts + (size_t)f * n;
            const float4* fw = nullptr;
            const float4* bw = nullptr;
            if (f > 0)
            {
                arap(dRowPtr, dCols, dW, pts + (size_t)(f - 1) * n, cur, dFw.get());
                fw = dFw.get();
            }
            if (f < F - 1)
            {
                arap(dRowPtr, dCols, dW, pts + (size_t)(f + 1) * n, cur, dBw.get());
                bw = dBw.get();
            }
            arap::AssignResult r = assign(f, cur, false);
            gradEnergyKernel<<<blocksFor(n), 256>>>(n, cur, r.counts, r.sums, fw, bw, wL, wS, grad + (size_t)f * n,
                                                    dEnergy.get(), f, dFlags.get(), dOrphans.get(), dFlags.get() + 1);
            CU(cudaGetLastError());
        }
        std::vector<double> e(2 * (size_t)F);
        dEnergy.download(e.data(), e.size());
        int flags[2];
        dFlags.download(flags, 2);
        if (flags[1])
            throw std::runtime_error("arapcuda: non-finite value in the global optimisation");

        // centers that lost all their cells: Lloyd offset to the nearest occupied cell
        if (flags[0] > 0)
        {
            std::vector<int> codes(flags[0]);
            dOrphans.download(codes.data(), codes.size());
            for (int code : codes)
            {
                int f = code / n;
                size_t k = (size_t)code;
                float4 pt, g;
                CU(cudaMemcpy(&pt, pts + k, sizeof(float4), cudaMemcpyDeviceToHost));
                CU(cudaMemcpy(&g, grad + k, sizeof(float4), cudaMemcpyDeviceToHost));
                float4 l = sub(nearestOccupied(*grids[f], pt), pt);
                g = add(make_float4(wL * l.x, wL * l.y, wL * l.z, wL * l.w), g);
                CU(cudaMemcpy(grad + k, &g, sizeof(float4), cudaMemcpyHostToDevice));
                e[2 * (size_t)f] += wL * lengthSquared(l);
            }
        }
        double total = 0, lloyd = 0;
        for (size_t f = 0; f < (size_t)F; f++)
        {
            lloyd += e[2 * f];
            total += e[2 * f] + e[2 * f + 1];
        }
        if (debug)
            fprintf(stderr, "[arapcuda improve] Lloyd: %.8g, ARAP: %.8g, total: %.8g, orphans: %d\n", lloyd, total - lloyd, total, flags[0]);
        return total;
    }

    // GlobalOptimizer.Optimize: gradient steps with a halving line search
    void optimize(ImproveRound& round)
    {
        double energy = evaluate(dP.get(), dG.get());
        round.energy.push_back(energy);
        size_t total = (size_t)F * n;
        unsigned blocks = (unsigned)((total + 255) / 256);
        for (int it = 0; it < p.max_iterations; it++)
        {
            bool improved = false;
            float lambda = 0.1f;
            for (int attempt = 0; attempt < 20; attempt++)
            {
                candidateKernel<<<blocks, 256>>>(total, dP.get(), dG.get(), lambda, dC.get());
                CU(cudaGetLastError());
                double e = evaluate(dC.get(), dGC.get());
                round.attempts++;
                if (e < energy)
                {
                    // the candidate's gradient is the next iteration's (GlobalOptimizer recomputes it)
                    dP.swap(dC);
                    dG.swap(dGC);
                    energy = e;
                    round.energy.push_back(e);
                    round.lambda.push_back(lambda);
                    improved = true;
                    break;
                }
                lambda *= 0.5f;
            }
            if (!improved)
                break;
        }
    }
};

} // namespace

ImproveResult improve(const std::vector<MeshView>& meshes, const float* centers, int n, const ImproveParams& params)
{
    Improver improver(meshes, centers, n, params);
    return improver.run();
}

} // namespace arapcuda
