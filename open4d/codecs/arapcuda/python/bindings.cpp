// Python bindings (module arapcuda._core); the public API is in arapcuda/__init__.py.

#include "improve.hpp"
#include "tracker.hpp"

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>

namespace py = pybind11;
using namespace arapcuda;

namespace {

using FloatArray = py::array_t<float, py::array::c_style | py::array::forcecast>;
using IndexArray = py::array_t<int32_t, py::array::c_style | py::array::forcecast>;

py::object addFrame(Tracker& tracker, FloatArray vertices, IndexArray triangles)
{
    if (vertices.ndim() != 2 || vertices.shape(1) != 3)
        throw py::value_error("vertices must have shape (V, 3)");
    if (triangles.ndim() != 2 || triangles.shape(1) != 3)
        throw py::value_error("triangles must have shape (T, 3)");
    MeshView mesh{ vertices.data(), (int)vertices.shape(0), triangles.data(), (int)triangles.shape(0) };

    Frame f;
    {
        py::gil_scoped_release release;
        f = tracker.add_frame(mesh);
    }

    const py::ssize_t n = tracker.params().centers;
    FloatArray centers({ n, (py::ssize_t)3 });
    std::copy(f.centers.begin(), f.centers.end(), centers.mutable_data());

    py::object transforms = py::none();
    if (!f.transforms.empty())
    {
        FloatArray t({ n, (py::ssize_t)3, (py::ssize_t)4 });   // [R | t]
        float* out = t.mutable_data();
        for (py::ssize_t i = 0; i < n; i++)
        {
            const float* src = &f.transforms[12 * i];
            for (int r = 0; r < 3; r++)
            {
                for (int c = 0; c < 3; c++)
                    out[12 * i + 4 * r + c] = src[3 * r + c];
                out[12 * i + 4 * r + 3] = src[9 + r];
            }
        }
        transforms = t;
    }

    py::dict result;
    result["centers"] = centers;
    result["transforms"] = transforms;
    result["iterations"] = f.iterations;
    result["seconds"] = f.seconds;
    return result;
}

// improve(meshes, centers, params): meshes is a list of (vertices, triangles), centers (F, N, 3)
py::object improveSequence(py::list meshes, FloatArray centers, const ImproveParams& params)
{
    if (centers.ndim() != 3 || centers.shape(2) != 3)
        throw py::value_error("centers must have shape (F, N, 3)");
    const py::ssize_t F = centers.shape(0), n = centers.shape(1);
    if ((py::ssize_t)py::len(meshes) != F)
        throw py::value_error("need one mesh per frame of centers");

    std::vector<FloatArray> keepV;   // keep the converted arrays alive
    std::vector<IndexArray> keepT;
    std::vector<MeshView> views;
    for (py::handle item : meshes)
    {
        py::tuple mesh = py::reinterpret_borrow<py::object>(item).cast<py::tuple>();
        if (mesh.size() != 2)
            throw py::value_error("each mesh must be a (vertices, triangles) pair");
        FloatArray v = mesh[0].cast<FloatArray>();
        IndexArray t = mesh[1].cast<IndexArray>();
        if (v.ndim() != 2 || v.shape(1) != 3 || t.ndim() != 2 || t.shape(1) != 3)
            throw py::value_error("vertices must have shape (V, 3) and triangles (T, 3)");
        views.push_back(MeshView{ v.data(), (int)v.shape(0), t.data(), (int)t.shape(0) });
        keepV.push_back(v);
        keepT.push_back(t);
    }

    ImproveResult r;
    {
        py::gil_scoped_release release;
        r = improve(views, centers.data(), (int)n, params);
    }

    const py::ssize_t m = r.centers;
    FloatArray pos({ F, m, (py::ssize_t)3 });
    std::copy(r.positions.begin(), r.positions.end(), pos.mutable_data());
    FloatArray tf({ F, m, (py::ssize_t)3, (py::ssize_t)4 });   // [R | t]
    float* out = tf.mutable_data();
    for (py::ssize_t k = 0; k < F * m; k++)
    {
        const float* src = &r.transforms[12 * k];
        for (int row = 0; row < 3; row++)
        {
            for (int c = 0; c < 3; c++)
                out[12 * k + 4 * row + c] = src[3 * row + c];
            out[12 * k + 4 * row + 3] = src[9 + row];
        }
    }
    py::array_t<int32_t> kept((py::ssize_t)r.kept.size());
    std::copy(r.kept.begin(), r.kept.end(), kept.mutable_data());

    py::list rounds;
    for (const ImproveRound& rd : r.rounds)
    {
        py::dict d;
        d["removed"] = py::array_t<int32_t>((py::ssize_t)rd.removed.size(), rd.removed.data());
        d["energy"] = py::array_t<double>((py::ssize_t)rd.energy.size(), rd.energy.data());
        d["lambda"] = py::array_t<double>((py::ssize_t)rd.lambda.size(), rd.lambda.data());
        d["iterations"] = (int)rd.lambda.size();
        d["attempts"] = rd.attempts;
        d["seconds"] = rd.seconds;
        rounds.append(d);
    }

    py::dict result;
    result["centers"] = pos;
    result["transforms"] = tf;
    result["kept"] = kept;
    result["rounds"] = rounds;
    result["seconds"] = r.seconds;
    return result;
}

} // namespace

PYBIND11_MODULE(_core, m)
{
    py::class_<Params>(m, "Params")
        .def(py::init<>())
        .def_readwrite("centers", &Params::centers)
        .def_readwrite("grid_resolution", &Params::grid_resolution)
        .def_readwrite("gradient_threshold", &Params::gradient_threshold)
        .def_readwrite("smooth_sigma", &Params::smooth_sigma)
        .def_readwrite("smooth_sigma2", &Params::smooth_sigma2)
        .def_readwrite("arap_cutoff", &Params::arap_cutoff)
        .def_readwrite("apply_lloyd", &Params::apply_lloyd)
        .def_readwrite("apply_smooth", &Params::apply_smooth)
        .def_readwrite("presmooth_iterations", &Params::presmooth_iterations)
        .def_readwrite("max_iterations", &Params::max_iterations)
        .def_readwrite("init_iterations", &Params::init_iterations)
        .def_readwrite("seed", &Params::seed)
        .def_readwrite("device", &Params::device);

    py::class_<Tracker>(m, "Tracker")
        .def(py::init<const Params&>())
        .def("add_frame", &addFrame, py::arg("vertices"), py::arg("triangles"))
        .def_property_readonly("frame_count", &Tracker::frame_count);

    py::class_<ImproveParams>(m, "ImproveParams")
        .def(py::init<>())
        .def_readwrite("grid_resolution", &ImproveParams::grid_resolution)
        .def_readwrite("smooth_sigma", &ImproveParams::smooth_sigma)
        .def_readwrite("smooth_sigma2", &ImproveParams::smooth_sigma2)
        .def_readwrite("arap_cutoff", &ImproveParams::arap_cutoff)
        .def_readwrite("apply_lloyd", &ImproveParams::apply_lloyd)
        .def_readwrite("apply_smooth", &ImproveParams::apply_smooth)
        .def_readwrite("filter_count", &ImproveParams::filter_count)
        .def_readwrite("rounds", &ImproveParams::rounds)
        .def_readwrite("max_iterations", &ImproveParams::max_iterations)
        .def_readwrite("first_frame_fixed", &ImproveParams::first_frame_fixed)
        .def_readwrite("device", &ImproveParams::device);

    m.def("improve", &improveSequence, py::arg("meshes"), py::arg("centers"), py::arg("params"));
    m.def("device_count", &device_count);
}
