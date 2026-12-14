// The tracking loop (ForwardTracking + MaxTransformDistSmoothWeights of the C#
// tracker) with every per-center step on the GPU:
//   frame 0   voxelize, place centers randomly, 100 Lloyd iterations, affinity
//             from spatial distance
//   frame i   update the affinity with frame i-1's motion, keep neighbours with
//             affinity > cutoff, extrapolate, ARAP pre-smoothing, then average
//             ARAP and Lloyd steps until no center moves more than the threshold

#include "tracker.hpp"
#include "kernels.h"

#include "dotnet_random.h"
#include "nearest.h"
#include "transform_distance.cuh"
#include "tracker_common.cuh"

#include <cuda_runtime.h>
#include <thrust/execution_policy.h>
#include <thrust/scan.h>

#include <algorithm>
#include <cfloat>
#include <chrono>
#include <cmath>
#include <cstring>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>

namespace arapcuda {
namespace {

// VolumeGrid.RandomSample + Perturb: distinct random occupied cells, jittered.
std::vector<float4> randomCenters(const Grid& g, int count, int seed)
{
    size_t occupiedCells = 0;
    for (unsigned char byte : g.bits)
        occupiedCells += __builtin_popcount(byte);
    if ((size_t)count > occupiedCells)
        throw std::invalid_argument("arapcuda: more centers than occupied voxels in the first frame "
                                    "(is the mesh closed? try a higher grid_resolution)");

    // The C# code keeps the samples in a HashSet<Triangle>, whose hash is
    // V1*1000 ^ V2*100 ^ V3 and whose equality ignores vertex order; reproduce
    // both so a seeded run picks the same cells.
    struct Cell { int x, y, z; };
    std::unordered_map<int, std::vector<Cell>> taken;
    auto contains = [&](const Cell& c) {
        auto it = taken.find((c.x * 1000) ^ (c.y * 100) ^ c.z);
        if (it == taken.end())
            return false;
        for (const Cell& s : it->second)
        {
            auto in = [&](int v) { return v == c.x || v == c.y || v == c.z; };
            if (in(s.x) && in(s.y) && in(s.z))
                return true;
        }
        return false;
    };

    std::vector<float4> pts(count);
    DotNetRandom rnd(seed);
    for (int i = 0; i < count; i++)
    {
        Cell c;
        do
        {
            c.x = rnd.next(g.X);
            c.y = rnd.next(g.Y);
            c.z = rnd.next(g.Z);
        } while (!g.occupied(c.x, c.y, c.z) || contains(c));
        taken[(c.x * 1000) ^ (c.y * 100) ^ c.z].push_back(c);
        pts[i] = g.cell(c.x, c.y, c.z);
    }

    DotNetRandom jitter(seed);
    float scale = g.a * 0.01f;
    for (float4& p : pts)
    {
        float dx = (float)jitter.next_double() - 0.5f;
        float dy = (float)jitter.next_double() - 0.5f;
        float dz = (float)jitter.next_double() - 0.5f;
        p = add(p, make_float4(dx * scale, dy * scale, dz * scale, 0.0f));
    }
    return pts;
}

} // namespace

// --------------------------------------------------------------------- Tracker

struct Tracker::Impl
{
    Params p;
    int frames = 0;
    int n;
    float kSp, kTf;

    std::unique_ptr<Grid> lastGrid;   // grid of the last tracked frame (for the pending affinity update)
    bool pendingUpdate = false;

    DeviceArray<float4> dPrev2, dPrev, dCur, dGrad;   // centers in frames i-2, i-1, i; ARAP offsets
    DeviceArray<float> dTransforms, dW, dMaxSp, dMaxTf, dCenters;
    DeviceArray<int> dRowPtr, dCols, dCounts, dOrphans;
    DeviceArray<Status> dStatus;

    explicit Impl(const Params& params) : p(params), n(params.centers)
    {
        if (p.centers < 1 || p.grid_resolution < 1 || p.max_iterations < 1 || p.init_iterations < 0 || p.presmooth_iterations < 0)
            throw std::invalid_argument("arapcuda: invalid parameters");
        if (!(p.smooth_sigma > 0) || !(p.smooth_sigma2 > 0) || !(p.apply_lloyd + p.apply_smooth > 0))
            throw std::invalid_argument("arapcuda: sigmas and term weights must be positive");
        // Config.loadConfigXML: affinity halves at sigma
        kSp = (float)(std::log(0.5) / -(p.smooth_sigma * p.smooth_sigma));
        kTf = (float)(std::log(0.5) / -(p.smooth_sigma2 * p.smooth_sigma2));

        CU(cudaSetDevice(p.device));
        size_t nn = (size_t)n * n;
        dPrev2.resize(n); dPrev.resize(n); dCur.resize(n); dGrad.resize(n);
        dTransforms.resize(12 * (size_t)n);
        dW.resize(nn); dMaxSp.resize(nn); dMaxTf.resize(nn);
        dCenters.resize(13 * (size_t)n);
        dRowPtr.resize(n + 1); dCols.resize(nn); dCounts.resize(n); dOrphans.resize(n);
        dStatus.resize(1);
        CU(cudaMemset(dMaxTf.get(), 0, nn * sizeof(float)));
    }

    arap::AssignResult assign(const Grid& grid, bool second)
    {
        arap::AssignResult r;
        checkNative(arap::assignDevice(grid.native, dCur.get(), n, second, &r));
        return r;
    }

    // ARAP offsets of all centers (prev -> cur) into dGrad, transforms into dTransforms
    void arapStep()
    {
        arapKernel<<<blocksFor(n * 32, 128), 128>>>(n, dRowPtr.get(), dCols.get(), dW.get(), dPrev.get(), dCur.get(),
                                                   dGrad.get(), dTransforms.get());
        CU(cudaGetLastError());
    }

    // Reads the iteration status; centers that lost all their cells move to the
    // nearest occupied cell instead of their (undefined) centroid.
    Status finishStep(const Grid& grid, bool combined)
    {
        Status st;
        dStatus.download(&st, 1);
        if (st.orphans > 0)
        {
            std::vector<int> idx(st.orphans);
            dOrphans.download(idx.data(), st.orphans);
            for (int i : idx)
            {
                float4 pt, smooth;
                CU(cudaMemcpy(&pt, dCur.get() + i, sizeof(float4), cudaMemcpyDeviceToHost));
                float4 lloyd = sub(nearestOccupied(grid, pt), pt);
                float4 next = add(pt, lloyd);
                if (combined)
                {
                    CU(cudaMemcpy(&smooth, dGrad.get() + i, sizeof(float4), cudaMemcpyDeviceToHost));
                    float4 A = add(pt, lloyd), B = add(pt, smooth);
                    float wL = p.apply_lloyd, wS = p.apply_smooth, wSum = wL + wS;
                    next = make_float4((wL * A.x + wS * B.x) / wSum, (wL * A.y + wS * B.y) / wSum,
                                       (wL * A.z + wS * B.z) / wSum, (wL * A.w + wS * B.w) / wSum);
                    if (!std::isfinite(lengthSquared(sub(A, next))) || !std::isfinite(lengthSquared(sub(B, next))))
                        st.nonFinite = 1;
                    else
                    {
                        float move = lengthSquared(sub(next, pt));
                        unsigned bits;
                        std::memcpy(&bits, &move, sizeof bits);
                        st.maxMove = std::max(st.maxMove, bits);
                    }
                }
                CU(cudaMemcpy(dCur.get() + i, &next, sizeof(float4), cudaMemcpyHostToDevice));
            }
        }
        if (st.nonFinite)
            throw std::runtime_error("arapcuda: non-finite center position in frame " + std::to_string(frames));
        return st;
    }

    void resetStatus() { CU(cudaMemsetAsync(dStatus.get(), 0, sizeof(Status))); }

    void neighbours()
    {
        neighbourCountKernel<<<n, 256>>>(n, dW.get(), p.arap_cutoff, dRowPtr.get());
        CU(cudaGetLastError());
        CU(cudaMemsetAsync(dRowPtr.get() + n, 0, sizeof(int)));
        thrust::exclusive_scan(thrust::device, dRowPtr.get(), dRowPtr.get() + n + 1, dRowPtr.get());
        neighbourFillKernel<<<n, 32>>>(n, dW.get(), p.arap_cutoff, dRowPtr.get(), dCols.get());
        CU(cudaGetLastError());
    }

    void affinity(bool first)
    {
        affinityKernel<<<(unsigned)(((size_t)n * n + 255) / 256), 256>>>(n, dMaxSp.get(), dMaxTf.get(), kSp, kTf, dW.get(), first);
        CU(cudaGetLastError());
    }

    void spatialMax(bool first)
    {
        dim3 block(32, 8);
        spatialMaxKernel<<<pairGrid(n, block), block>>>(n, dCur.get(), dMaxSp.get(), first);
        CU(cudaGetLastError());
    }

    // MaxTransformDistSmoothWeights.Update after frame i (dCur, grid and dTransforms of frame i)
    void updateAffinity(const Grid& grid)
    {
        spatialMax(false);
        arap::AssignResult r = assign(grid, true);
        momentsKernel<<<blocksFor(n), 256>>>(n, dCur.get(), r.counts, r.sums, r.second, dCounts.get(), dCenters.get());
        CU(cudaGetLastError());
        dim3 block(32, 8);
        transformMaxKernel<<<pairGrid(n, block), block>>>(n, dCounts.get(), dCenters.get(), dTransforms.get(), dMaxTf.get());
        CU(cudaGetLastError());
        affinity(false);
    }

    int firstFrame(const Grid& grid)
    {
        std::vector<float4> start = randomCenters(grid, n, p.seed);
        dCur.upload(start.data(), n);
        for (int it = 0; it < p.init_iterations; it++)
        {
            resetStatus();
            arap::AssignResult r = assign(grid, false);
            lloydStepKernel<<<blocksFor(n), 256>>>(n, dCur.get(), r.counts, r.sums, 1.8f, dStatus.get(), dOrphans.get());
            CU(cudaGetLastError());
            finishStep(grid, false);
        }
        spatialMax(true);
        affinity(true);
        return p.init_iterations;
    }

    int nextFrame(const Grid& grid)
    {
        neighbours();

        // Extrapolate: constant velocity (frame 1 starts from frame 0)
        dPrev2.swap(dPrev);
        dPrev.swap(dCur);
        if (frames > 1)
            extrapolateKernel<<<blocksFor(n), 256>>>(n, dCur.get(), dPrev.get(), dPrev2.get());
        else
            CU(cudaMemcpyAsync(dCur.get(), dPrev.get(), sizeof(float4) * n, cudaMemcpyDeviceToDevice));
        CU(cudaGetLastError());

        for (int it = 0; it < p.presmooth_iterations; it++)
        {
            arapStep();
            addKernel<<<blocksFor(n), 256>>>(n, dCur.get(), dGrad.get());
            CU(cudaGetLastError());
        }

        // ForwardTracking.OptimizeFrame
        const double thresholdSquared = p.gradient_threshold * p.gradient_threshold;
        const float wL = p.apply_lloyd, wS = p.apply_smooth, wSum = wL + wS;
        int it = 0;
        bool stop = false;
        while (!stop && it < p.max_iterations)
        {
            resetStatus();
            arapStep();
            arap::AssignResult r = assign(grid, false);
            combineKernel<<<blocksFor(n), 256>>>(n, dCur.get(), dGrad.get(), r.counts, r.sums, wL, wS, wSum,
                                                 dStatus.get(), dOrphans.get());
            CU(cudaGetLastError());
            Status st = finishStep(grid, true);
            float maxMove;
            std::memcpy(&maxMove, &st.maxMove, sizeof maxMove);
            stop = (double)maxMove < thresholdSquared;
            it++;
        }

        arapStep();   // final transforms prev -> cur, also used by the next affinity update
        return it;
    }

    Frame addFrame(const MeshView& mesh)
    {
        auto t0 = std::chrono::steady_clock::now();
        CU(cudaSetDevice(p.device));
        std::unique_ptr<Grid> grid = voxelize(mesh, p.grid_resolution);

        if (pendingUpdate)
        {
            updateAffinity(*lastGrid);
            pendingUpdate = false;
        }
        lastGrid.reset();

        Frame f;
        if (frames == 0)
        {
            f.iterations = firstFrame(*grid);
        }
        else
        {
            f.iterations = nextFrame(*grid);
            f.transforms.resize(12 * (size_t)n);
            dTransforms.download(f.transforms.data(), f.transforms.size());
            pendingUpdate = true;
        }
        lastGrid = std::move(grid);
        frames++;

        std::vector<float4> centers(n);
        dCur.download(centers.data(), n);
        f.centers.resize(3 * (size_t)n);
        for (int i = 0; i < n; i++)
        {
            f.centers[3 * i] = centers[i].x;
            f.centers[3 * i + 1] = centers[i].y;
            f.centers[3 * i + 2] = centers[i].z;
        }
        f.seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        return f;
    }
};

Tracker::Tracker(const Params& params) : impl_(std::make_unique<Impl>(params)) {}
Tracker::~Tracker() = default;
Tracker::Tracker(Tracker&&) noexcept = default;
Tracker& Tracker::operator=(Tracker&&) noexcept = default;

Frame Tracker::add_frame(const MeshView& mesh) { return impl_->addFrame(mesh); }
int Tracker::frame_count() const { return impl_->frames; }
const Params& Tracker::params() const { return impl_->p; }

int device_count()
{
    int n = 0;
    return cudaGetDeviceCount(&n) == cudaSuccess ? n : 0;
}

} // namespace arapcuda
