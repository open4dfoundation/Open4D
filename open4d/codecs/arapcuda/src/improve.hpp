// Global optimisation of a forward-tracked sequence (the improvement mode of the
// C# tracker: Program.Improvement, GlobalOptimizer, OverallTransformDistSmoothWeights;
// Dvorak et al., ICCS 2023), on the GPU.
//
// Each round:
//   1. affinity from the whole sequence: the largest spatial distance of each pair
//      of centers over all frames gives an initial affinity, used to fit each
//      center's motion; the largest transform distance over all frames then gives
//      the motion-based affinity used below;
//   2. the filter_count most irregular centers (largest distance to the nearest
//      other trajectory) are removed;
//   3. all frames are optimised together by gradient steps on
//        E = sum_f sum_i apply_lloyd |lloyd_i(f)|^2 + apply_smooth (|fw_i(f)|^2 + |bw_i(f)|^2)
//      (Lloyd offset, and ARAP offsets predicted from the previous and the next
//      frame), with a halving line search, for up to max_iterations steps.
#pragma once

#include "tracker.hpp"

#include <vector>

namespace arapcuda {

struct ImproveParams
{
    int grid_resolution = 512;      // as in forward tracking
    float smooth_sigma = 0.125f;    // spatial distance at which the initial affinity falls to 1/2
    float smooth_sigma2 = 0.03f;    // transform difference at which the motion affinity falls to 1/2
    float arap_cutoff = 0.001f;     // neighbours with a lower affinity are ignored
    float apply_lloyd = 0.5f;       // weight of the even-spread term
    float apply_smooth = 1.0f;      // weight of each ARAP term
    int filter_count = 5;           // centers removed per round
    int rounds = 1;                 // numberOfImprovements
    int max_iterations = 30;        // gradient steps per round
    bool first_frame_fixed = false; // keep frame 0's centers in place
    int device = 0;
};

struct ImproveRound
{
    std::vector<int> removed;       // indices into the input centers
    std::vector<double> energy;     // before the first step, then after each accepted step
    std::vector<double> lambda;     // step size of each accepted step
    int attempts = 0;               // energy evaluations in the line searches
    double seconds = 0;
};

struct ImproveResult
{
    int frames = 0, centers = 0;    // centers left after filtering
    std::vector<float> positions;   // frames x centers x 3
    std::vector<float> transforms;  // frames x centers x 12 (R row major, t); identity for frame 0
    std::vector<int> kept;          // index into the input centers of each remaining center
    std::vector<ImproveRound> rounds;
    double seconds = 0;
};

// meshes: one per frame. centers: frames x n x 3, the forward-tracking result.
ImproveResult improve(const std::vector<MeshView>& meshes, const float* centers, int n, const ImproveParams& params);

} // namespace arapcuda
