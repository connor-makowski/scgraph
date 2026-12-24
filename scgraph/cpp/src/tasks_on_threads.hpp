#pragma once
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdlib>
#include <exception>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>
#ifdef __linux__
#include <sched.h>
#endif

// run_tasks_on_threads shares the tasks of a kernel between the threads of the machine.
//
// WHAT IT ANSWERS
//   A kernel has some tasks that do not depend on each other: the windows of a reduction
//   rule, the chains of a reduction. run_tasks_on_threads runs each task once, on as many threads
//   as the process has processors. A processor is one logical CPU: a core with two hardware
//   threads counts as two. A machine with 2 processors uses 2 threads and a machine with 32
//   uses 32, with no setting. A kernel with one task, or a process with one processor, runs
//   the tasks on the calling thread, and starts no thread.
//
// HOW MANY THREADS
//   count_threads_for_tasks gives the count: one thread for each processor of the process, and at
//   most one thread for each task. On Linux, the processors of a process are the ones that
//   it may run on: `taskset` or the processor set of a container can give it fewer than
//   the machine has. On another system, they are the processors of the machine.
//   The environment variable SCGRAPH_MAX_THREADS lowers the count. A user who shares a
//   machine, or who runs several processes, sets it to the count of threads that one call
//   may use. A container can also limit the processor time of a process without a processor
//   set. The system does not report that limit, so such a container needs the variable too.
//   With SCGRAPH_MAX_THREADS=1, run_tasks_on_threads starts no thread.
//   count_threads_for_tasks throws for a value that is not a whole number of 1 or more. A wrong
//   setting is an error, and no kernel guesses a count.
//   Example: with 8 processors, 140 tasks run on 8 threads, 3 tasks on 3 threads, and 140
//   tasks with SCGRAPH_MAX_THREADS=2 on 2 threads.
//
// HOW A RUN GOES
//   The tasks have the ids 0 to task_count - 1. Each thread takes the next id that no
//   thread took, runs its task, and goes on until no id is left. So a thread that gets a
//   long task does not hold back the others. A task gets its id, and the id of its thread,
//   0 to thread count - 1. A kernel keeps one context for each thread: the arrays that the
//   thread reuses from one task to the next. No other thread reads it.
//   A task that throws stops the run. The other threads end their current task and take no
//   new one, and run_tasks_on_threads throws the first exception again on the calling thread.
//   When the system cannot start a thread, the started threads take no new task,
//   run_tasks_on_threads joins them, and it throws the error of the system.
//
// WHAT A TASK MAY DO
//   Two tasks may run at the same time, in any order. A task must write only to memory
//   that no other task reads or writes: its own part of an array, or the context of its
//   thread. The result of a kernel must not depend on the count of threads.

// This function returns the count of processors of the process, or 0 when the system does not
// know their count.
inline int64_t count_processors_of_the_process() {
#ifdef __linux__
    // The call fails on a machine with more processors than a cpu_set_t holds
    cpu_set_t processors;
    if (sched_getaffinity(0, sizeof(processors), &processors) == 0) {
        return CPU_COUNT(&processors);
    }
#endif
    return std::thread::hardware_concurrency();
}

// This function returns the count of threads for `task_count` tasks. It throws
// std::invalid_argument when SCGRAPH_MAX_THREADS is not a whole number of 1 or more.
inline int count_threads_for_tasks(int64_t task_count) {
    int64_t thread_count = count_processors_of_the_process();
    // `value` is the text of the variable, and `limit` is the number that it holds.
    if (const char* value = std::getenv("SCGRAPH_MAX_THREADS")) {
        char* end = nullptr;
        const long long limit = std::strtoll(value, &end, 10);
        if (end == value || *end != '\0' || limit < 1) {
            throw std::invalid_argument("SCGRAPH_MAX_THREADS must be a whole number of 1 or more, not '" +
                                        std::string(value) + "'");
        }
        thread_count = std::min<int64_t>(thread_count, limit);
    }
    // With 0 processors known, the tasks run on the calling thread
    return static_cast<int>(std::max<int64_t>(1, std::min(thread_count, task_count)));
}

// This function runs task(task_id, thread_id) once for each task id from 0 to task_count - 1, on
// `thread_count` threads. `thread_count` is the count that count_threads_for_tasks gave for these
// tasks.
template <typename Task>
void run_tasks_on_threads(int64_t task_count, int thread_count, Task&& task) {
    std::atomic<int64_t> next_task_id{0};
    std::exception_ptr first_exception;
    std::mutex exception_mutex;
    const auto run_thread = [&](int thread_id) {
        try {
            for (int64_t task_id = next_task_id.fetch_add(1); task_id < task_count;
                 task_id = next_task_id.fetch_add(1)) {
                task(task_id, thread_id);
            }
        } catch (...) {
            const std::lock_guard<std::mutex> lock(exception_mutex);
            if (!first_exception) {
                first_exception = std::current_exception();
            }
            // No thread takes a new task
            next_task_id.store(task_count);
        }
    };
    std::vector<std::thread> threads;
    threads.reserve(thread_count - 1);
    const auto join_threads = [&threads] {
        for (std::thread& thread : threads) {
            thread.join();
        }
    };
    try {
        for (int thread_id = 1; thread_id < thread_count; ++thread_id) {
            threads.emplace_back(run_thread, thread_id);
        }
    } catch (...) {
        // The function joins the started threads before the exception leaves. The destruction of
        // a thread that still runs ends the process.
        next_task_id.store(task_count);
        join_threads();
        throw;
    }
    // The calling thread is thread 0
    run_thread(0);
    join_threads();
    if (first_exception) {
        std::rethrow_exception(first_exception);
    }
}
