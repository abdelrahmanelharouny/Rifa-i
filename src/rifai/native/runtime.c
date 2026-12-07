#define _XOPEN_SOURCE 700
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <inttypes.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <errno.h>
#include <string.h>
#include <stdatomic.h>
#include <setjmp.h>
#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#else
#include <pthread.h>
#endif
#ifndef RIF_NATIVE_ALLOW_FILE_IO
#define RIF_NATIVE_ALLOW_FILE_IO 0
#endif
#ifndef RIF_NATIVE_ALLOW_FILE_READ
#define RIF_NATIVE_ALLOW_FILE_READ RIF_NATIVE_ALLOW_FILE_IO
#endif
#ifndef RIF_NATIVE_ALLOW_FILE_WRITE
#define RIF_NATIVE_ALLOW_FILE_WRITE RIF_NATIVE_ALLOW_FILE_IO
#endif
#ifndef RIF_NATIVE_ALLOW_CONSOLE_WRITE
#define RIF_NATIVE_ALLOW_CONSOLE_WRITE 1
#endif
#ifndef RIF_NATIVE_ALLOW_STATE
#define RIF_NATIVE_ALLOW_STATE 1
#endif
#if RIF_NATIVE_ALLOW_FILE_IO
#include <sys/stat.h>
#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#ifndef PATH_MAX
#define PATH_MAX 32768
#endif
#else
#include <unistd.h>
#ifndef PATH_MAX
#define PATH_MAX 4096
#endif
#endif
#endif
#ifndef RIF_NATIVE_FILE_ROOT
#define RIF_NATIVE_FILE_ROOT "."
#endif
#ifndef RIF_NATIVE_FILE_READ_ROOT
#define RIF_NATIVE_FILE_READ_ROOT RIF_NATIVE_FILE_ROOT
#endif
#ifndef RIF_NATIVE_FILE_WRITE_ROOT
#define RIF_NATIVE_FILE_WRITE_ROOT RIF_NATIVE_FILE_ROOT
#endif
#ifndef RIF_NATIVE_MAX_FILE_BYTES
#define RIF_NATIVE_MAX_FILE_BYTES ((size_t)1048576)
#endif

#ifndef RIF_NATIVE_MAX_ALLOC_BYTES
#define RIF_NATIVE_MAX_ALLOC_BYTES ((size_t)268435456)
#endif
#ifndef RIF_NATIVE_MAX_STRING_LENGTH
#define RIF_NATIVE_MAX_STRING_LENGTH ((size_t)16777216)
#endif
#ifndef RIF_NATIVE_MAX_STRING_BYTES
#define RIF_NATIVE_MAX_STRING_BYTES (RIF_NATIVE_MAX_STRING_LENGTH * 4U)
#endif
#ifndef RIF_NATIVE_MAX_INTEGER_BITS
#define RIF_NATIVE_MAX_INTEGER_BITS ((size_t)1000000)
#endif
#ifndef RIF_NATIVE_MAX_ARRAY_ITEMS
#define RIF_NATIVE_MAX_ARRAY_ITEMS ((size_t)1000000)
#endif
#ifndef RIF_NATIVE_MAX_OUTPUT_CHARS
#define RIF_NATIVE_MAX_OUTPUT_CHARS ((size_t)16777216)
#endif
#ifndef RIF_NATIVE_MAX_CALL_DEPTH
#define RIF_NATIVE_MAX_CALL_DEPTH ((size_t)1024)
#endif
#ifndef RIF_NATIVE_MAX_STACK_DEPTH
#define RIF_NATIVE_MAX_STACK_DEPTH ((size_t)100000)
#endif
#ifndef RIF_NATIVE_MAX_STEPS
#define RIF_NATIVE_MAX_STEPS ((size_t)1000000)
#endif
#ifndef RIF_NATIVE_GC_THRESHOLD
#define RIF_NATIVE_GC_THRESHOLD ((size_t)512)
#endif
#ifndef RIF_NATIVE_GC_ENABLED
#define RIF_NATIVE_GC_ENABLED 1
#endif
#ifndef RIF_NATIVE_PROFILE
#define RIF_NATIVE_PROFILE 0
#endif
#define RIF_NATIVE_BIG_BASE UINT64_C(4294967296)
#ifndef RIF_NATIVE_WORKER_COUNT
#define RIF_NATIVE_WORKER_COUNT ((size_t)2)
#endif
#ifndef RIF_NATIVE_MAX_TASKS
#define RIF_NATIVE_MAX_TASKS ((size_t)100000)
#endif
#ifndef RIF_NATIVE_MAX_ACTORS
#define RIF_NATIVE_MAX_ACTORS ((size_t)4096)
#endif
#ifndef RIF_NATIVE_MAX_ACTOR_MAILBOX
#define RIF_NATIVE_MAX_ACTOR_MAILBOX ((size_t)65536)
#endif

#if defined(_WIN32)
typedef HANDLE rif_thread_t;
typedef CRITICAL_SECTION rif_mutex_t;
typedef CONDITION_VARIABLE rif_condition_t;
typedef SRWLOCK rif_rwlock_t;
static rif_rwlock_t rif_heap_world_lock = SRWLOCK_INIT;
static void rif_world_read_lock(void) { AcquireSRWLockShared(&rif_heap_world_lock); }
static void rif_world_write_lock(void) { AcquireSRWLockExclusive(&rif_heap_world_lock); }
static void rif_world_read_unlock(void) { ReleaseSRWLockShared(&rif_heap_world_lock); }
static void rif_world_write_unlock(void) { ReleaseSRWLockExclusive(&rif_heap_world_lock); }
static void rif_mutex_init(rif_mutex_t *mutex) { InitializeCriticalSection(mutex); }
static void rif_mutex_destroy(rif_mutex_t *mutex) { DeleteCriticalSection(mutex); }
static void rif_mutex_lock(rif_mutex_t *mutex) { EnterCriticalSection(mutex); }
static void rif_mutex_unlock(rif_mutex_t *mutex) { LeaveCriticalSection(mutex); }
static void rif_condition_init(rif_condition_t *condition) { InitializeConditionVariable(condition); }
static void rif_condition_wait(rif_condition_t *condition, rif_mutex_t *mutex) {
    (void)SleepConditionVariableCS(condition, mutex, INFINITE);
}
static void rif_condition_signal(rif_condition_t *condition) { WakeConditionVariable(condition); }
static void rif_condition_broadcast(rif_condition_t *condition) { WakeAllConditionVariable(condition); }
static void rif_condition_destroy(rif_condition_t *condition) { (void)condition; }
#else
typedef pthread_t rif_thread_t;
typedef pthread_mutex_t rif_mutex_t;
typedef pthread_cond_t rif_condition_t;
typedef pthread_rwlock_t rif_rwlock_t;
static rif_rwlock_t rif_heap_world_lock = PTHREAD_RWLOCK_INITIALIZER;
static void rif_world_read_lock(void) { (void)pthread_rwlock_rdlock(&rif_heap_world_lock); }
static void rif_world_write_lock(void) { (void)pthread_rwlock_wrlock(&rif_heap_world_lock); }
static void rif_world_read_unlock(void) { (void)pthread_rwlock_unlock(&rif_heap_world_lock); }
static void rif_world_write_unlock(void) { (void)pthread_rwlock_unlock(&rif_heap_world_lock); }
static void rif_mutex_init(rif_mutex_t *mutex) { (void)pthread_mutex_init(mutex, NULL); }
static void rif_mutex_destroy(rif_mutex_t *mutex) { (void)pthread_mutex_destroy(mutex); }
static void rif_mutex_lock(rif_mutex_t *mutex) { (void)pthread_mutex_lock(mutex); }
static void rif_mutex_unlock(rif_mutex_t *mutex) { (void)pthread_mutex_unlock(mutex); }
static void rif_condition_init(rif_condition_t *condition) { (void)pthread_cond_init(condition, NULL); }
static void rif_condition_wait(rif_condition_t *condition, rif_mutex_t *mutex) {
    (void)pthread_cond_wait(condition, mutex);
}
static void rif_condition_signal(rif_condition_t *condition) { (void)pthread_cond_signal(condition); }
static void rif_condition_broadcast(rif_condition_t *condition) { (void)pthread_cond_broadcast(condition); }
static void rif_condition_destroy(rif_condition_t *condition) { (void)pthread_cond_destroy(condition); }
#endif

typedef struct rif_job {
    void (*entry)(void *);
    void *argument;
    struct rif_job *next;
} rif_job;

static rif_mutex_t rif_job_mutex;
static rif_condition_t rif_job_condition;
static rif_thread_t *rif_worker_threads = NULL;
static size_t rif_worker_thread_count = 0;
static rif_job *rif_job_head = NULL;
static rif_job *rif_job_tail = NULL;
static bool rif_parallel_initialized = false;
static bool rif_parallel_stopping = false;
static atomic_size_t rif_parallel_active_workers = 0;
static atomic_size_t rif_parallel_peak_workers = 0;
static atomic_size_t rif_parallel_completed_tasks = 0;
static atomic_size_t rif_parallel_completed_actor_jobs = 0;
static atomic_flag rif_profile_lock = ATOMIC_FLAG_INIT;
static atomic_flag rif_ffi_lock = ATOMIC_FLAG_INIT;

static void rif_parallel_runtime_init(void);
static void rif_parallel_runtime_shutdown(void);
static void rif_parallel_submit(void (*entry)(void *), void *argument);

typedef struct {
    int sign;
    size_t length;
    uint32_t *limbs;
} rif_bigint;

typedef struct rif_object rif_object;

typedef enum {
    RIF_VALUE_INT = 1,
    RIF_VALUE_FLOAT,
    RIF_VALUE_BOOL,
    RIF_VALUE_STRING,
    RIF_VALUE_OBJECT
} rif_value_kind;

typedef struct {
    rif_value_kind kind;
    union {
        rif_bigint integer;
        double floating;
        bool boolean;
        const char *string;
        rif_object *object;
    } as;
} rif_value;

typedef rif_value (*rif_closure_entry)(
    size_t argument_count,
    const rif_value *arguments,
    size_t capture_count,
    const rif_value *captures
);

typedef enum {
    RIF_OBJECT_ARRAY = 1,
    RIF_OBJECT_STRUCT,
    RIF_OBJECT_ENUM,
    RIF_OBJECT_CLOSURE,
    RIF_OBJECT_TASK,
    RIF_OBJECT_ACTOR
} rif_object_kind;

typedef struct {
    const char *element_type;
    size_t length;
    size_t capacity;
    rif_value *items;
} rif_array_data;

typedef struct {
    size_t count;
    const char **names;
    const char **types;
    rif_value *values;
    bool *initialized;
} rif_struct_data;

typedef struct {
    const char *variant;
    size_t count;
    const char **types;
    rif_value *values;
} rif_enum_data;

typedef struct {
    rif_closure_entry entry;
    size_t arity;
    size_t capture_count;
    rif_value *captures;
} rif_closure_data;

typedef struct rif_task_data rif_task_data;
typedef struct rif_task_scope rif_task_scope;
typedef struct rif_actor_data rif_actor_data;
typedef struct rif_actor_message rif_actor_message;
typedef void (*rif_task_entry)(rif_object *);
typedef void (*rif_actor_handler_entry)(
    rif_object *, const char *, const rif_value *, size_t, rif_value *, bool *
);

struct rif_object {
    rif_object_kind kind;
    const char *type_name;
    union {
        rif_array_data array;
        rif_struct_data record;
        rif_enum_data enumeration;
        rif_closure_data closure;
        rif_task_data *task;
        rif_actor_data *actor;
    } as;
};

static void rif_parallel_runtime_init(void);
static void rif_parallel_runtime_shutdown(void);
static void rif_parallel_submit(void (*entry)(void *), void *argument);
static void rif_actor_dispatch(void *argument);
static rif_value rif_box_bool(bool value);
static rif_object *rif_object_new(rif_object_kind kind, const char *type_name);
static rif_object *rif_actor_spawn(
    const char *actor_type, rif_object *state, rif_actor_handler_entry handler
);
static void rif_actor_send(
    rif_object *actor, const char *method, const rif_value *arguments, size_t count
);
static rif_value rif_actor_ask(
    rif_object *actor, const char *method, const rif_value *arguments, size_t count
);

struct rif_task_data {
    rif_mutex_t mutex;
    rif_condition_t condition;
    rif_value *arguments;
    size_t argument_count;
    rif_task_entry entry;
    rif_value result;
    bool started;
    bool completed;
    bool cancelled;
    char error[256];
};

struct rif_task_scope {
    rif_task_scope *previous;
    rif_object **tasks;
    size_t count;
    size_t capacity;
};

struct rif_actor_message {
    char *method;
    rif_value *arguments;
    size_t argument_count;
    bool expects_reply;
    bool done;
    rif_value reply;
    char error[256];
    rif_mutex_t mutex;
    rif_condition_t condition;
    rif_actor_message *next;
};

struct rif_actor_data {
    rif_object *state;
    rif_actor_handler_entry handler;
    rif_mutex_t mutex;
    rif_condition_t idle_condition;
    rif_actor_message *head;
    rif_actor_message *tail;
    bool busy;
    bool failed;
    char error[256];
    rif_object *next_root;
};

typedef struct {
    const char *text;
    rif_bigint value;
} rif_integer_constant;

typedef enum {
    RIF_ROOT_INT = 1,
    RIF_ROOT_FLOAT,
    RIF_ROOT_BOOL,
    RIF_ROOT_STRING,
    RIF_ROOT_OBJECT
} rif_root_kind;

typedef struct {
    void *address;
    rif_root_kind kind;
    bool active;
} rif_root_slot;

typedef struct rif_root_frame {
    rif_root_slot *slots;
    size_t count;
    struct rif_root_frame *previous;
} rif_root_frame;

typedef struct {
    void *memory;
    size_t size;
    bool marked;
    bool is_object;
    size_t pending_next;
} rif_allocation;

static void rif_fail(const char *message);
static _Thread_local size_t rif_call_depth = 0;
static _Thread_local size_t rif_active_stack_slots = 0;
static _Thread_local size_t rif_executed_steps = 0;
static _Thread_local size_t rif_current_source_line = 0;
static _Thread_local size_t rif_current_source_column = 0;
static _Thread_local rif_root_frame *rif_root_top = NULL;
static _Thread_local rif_task_scope *rif_task_scope_top = NULL;
static _Thread_local bool rif_parallel_worker_active = false;
static _Thread_local jmp_buf rif_parallel_worker_jump;
static _Thread_local char rif_parallel_worker_error[256];
static size_t rif_output_chars = 0;
static size_t rif_allocations_since_gc = 0;
static size_t rif_allocated_bytes = 0;
static rif_allocation *rif_allocations = NULL;
static rif_object *rif_actor_registry_head = NULL;
static size_t rif_actor_registry_count = 0;
static size_t rif_allocation_count = 0;
static size_t rif_allocation_capacity = 0;
static rif_integer_constant *rif_integer_constants = NULL;
static size_t rif_integer_constant_count = 0;
static size_t rif_integer_constant_capacity = 0;

static void rif_gc_collect(void);
static size_t rif_utf8_length(const char *text);
static void rif_profile_write(void);


#define RIF_PROFILE_TABLE_SIZE 8192U
typedef struct {
    const char *function;
    size_t line;
    size_t count;
} rif_profile_entry;

static rif_profile_entry rif_profile_table[RIF_PROFILE_TABLE_SIZE];
static size_t rif_profile_event_count = 0;
static size_t rif_profile_instruction_count = 0;
static size_t rif_profile_dropped_events = 0;
static size_t rif_profile_allocation_events = 0;
static size_t rif_profile_gc_runs = 0;
static size_t rif_peak_allocated_bytes = 0;
static atomic_size_t rif_peak_call_depth = 0;

static void rif_profile_record(const char *function, size_t line) {
#if RIF_NATIVE_PROFILE
    if (function == NULL || rif_parallel_worker_active) return;
    while (atomic_flag_test_and_set_explicit(&rif_profile_lock, memory_order_acquire)) { }
    uint64_t hash = UINT64_C(1469598103934665603);
    for (const unsigned char *cursor = (const unsigned char *)function; *cursor; ++cursor) {
        hash ^= (uint64_t)*cursor;
        hash *= UINT64_C(1099511628211);
    }
    hash ^= (uint64_t)line;
    hash *= UINT64_C(1099511628211);
    size_t index = (size_t)(hash & (RIF_PROFILE_TABLE_SIZE - 1U));
    for (size_t probe = 0; probe < RIF_PROFILE_TABLE_SIZE; ++probe) {
        rif_profile_entry *entry = &rif_profile_table[index];
        if (entry->function == NULL) {
            entry->function = function;
            entry->line = line;
            entry->count = 1;
            ++rif_profile_event_count;
            if (line != 0) ++rif_profile_instruction_count;
            atomic_flag_clear_explicit(&rif_profile_lock, memory_order_release);
            return;
        }
        if (entry->line == line && strcmp(entry->function, function) == 0) {
            ++entry->count;
            ++rif_profile_event_count;
            if (line != 0) ++rif_profile_instruction_count;
            atomic_flag_clear_explicit(&rif_profile_lock, memory_order_release);
            return;
        }
        index = (index + 1U) & (RIF_PROFILE_TABLE_SIZE - 1U);
    }
    ++rif_profile_dropped_events;
    atomic_flag_clear_explicit(&rif_profile_lock, memory_order_release);
#else
    (void)function;
    (void)line;
#endif
}

static void rif_profile_write_string(FILE *stream, const char *value) {
    fputc('"', stream);
    for (const unsigned char *cursor = (const unsigned char *)value; *cursor; ++cursor) {
        switch (*cursor) {
            case '"': fputs("\\\"", stream); break;
            case '\\': fputs("\\\\", stream); break;
            case '\b': fputs("\\b", stream); break;
            case '\f': fputs("\\f", stream); break;
            case '\n': fputs("\\n", stream); break;
            case '\r': fputs("\\r", stream); break;
            case '\t': fputs("\\t", stream); break;
            default:
                if (*cursor < 0x20) fprintf(stream, "\\u%04x", (unsigned)*cursor);
                else fputc(*cursor, stream);
        }
    }
    fputc('"', stream);
}

static void rif_profile_write(void) {
#if RIF_NATIVE_PROFILE
    const char *path = getenv("RIFAI_NATIVE_PROFILE");
    if (path == NULL || *path == '\0') return;
    FILE *stream = fopen(path, "wb");
    if (stream == NULL) return;
    fprintf(stream,
        "{\n  \"schema\": \"rifai.native.profile.v1\",\n"
        "  \"status\": \"complete\",\n"
        "  \"summary\": {\n"
        "    \"profile_events\": %zu,\n"
        "    \"source_line_events\": %zu,\n"
        "    \"executed_steps\": %zu,\n"
        "    \"max_call_depth\": %zu,\n"
        "    \"allocation_events\": %zu,\n"
        "    \"live_allocated_bytes\": %zu,\n"
        "    \"peak_allocated_bytes\": %zu,\n"
        "    \"garbage_collection_runs\": %zu,\n"
        "    \"dropped_profile_events\": %zu,\n"
        "    \"configured_workers\": %zu,\n"
        "    \"peak_parallel_workers\": %zu,\n"
        "    \"parallel_tasks_completed\": %zu,\n"
        "    \"parallel_actor_jobs_completed\": %zu\n"
        "  },\n  \"functions\": [",
        rif_profile_event_count, rif_profile_instruction_count,
        rif_executed_steps, atomic_load_explicit(&rif_peak_call_depth, memory_order_relaxed), rif_profile_allocation_events,
        rif_allocated_bytes, rif_peak_allocated_bytes, rif_profile_gc_runs,
        rif_profile_dropped_events, RIF_NATIVE_WORKER_COUNT,
        atomic_load_explicit(&rif_parallel_peak_workers, memory_order_relaxed),
        atomic_load_explicit(&rif_parallel_completed_tasks, memory_order_relaxed),
        atomic_load_explicit(&rif_parallel_completed_actor_jobs, memory_order_relaxed));
    bool first = true;
    for (size_t index = 0; index < RIF_PROFILE_TABLE_SIZE; ++index) {
        rif_profile_entry *entry = &rif_profile_table[index];
        if (entry->function == NULL || entry->line != 0) continue;
        fprintf(stream, "%s{\"name\":", first ? "" : ",");
        rif_profile_write_string(stream, entry->function);
        fprintf(stream, ",\"calls\":%zu}", entry->count);
        first = false;
    }
    fputs("],\n  \"source_lines\": [", stream);
    first = true;
    for (size_t index = 0; index < RIF_PROFILE_TABLE_SIZE; ++index) {
        rif_profile_entry *entry = &rif_profile_table[index];
        if (entry->function == NULL || entry->line == 0) continue;
        fprintf(stream, "%s{\"function\":", first ? "" : ",");
        rif_profile_write_string(stream, entry->function);
        fprintf(stream, ",\"line\":%zu,\"executions\":%zu}",
                entry->line, entry->count);
        first = false;
    }
    fputs("]\n}\n", stream);
    fclose(stream);
#endif
}

static void rif_validate_string(const char *text);

static void rif_fail(const char *message) {
    if (rif_parallel_worker_active) {
        (void)snprintf(rif_parallel_worker_error, sizeof(rif_parallel_worker_error), "%s", message);
        longjmp(rif_parallel_worker_jump, 1);
    }
    if (rif_current_source_line > 0 && rif_current_source_column > 0) {
        fprintf(
            stderr,
            "Rifa'i native runtime error at line %zu, column %zu: %s\n",
            rif_current_source_line,
            rif_current_source_column,
            message
        );
    } else {
        fprintf(stderr, "Rifa'i native runtime error: %s\n", message);
    }
    exit(70);
}

static void rif_fail_limit(const char *name, size_t limit) {
    char message[192];
    int length = snprintf(message, sizeof(message), "%s (%zu) exceeded", name, limit);
    if (length < 0 || (size_t)length >= sizeof(message)) {
        rif_fail("configured native runtime limit exceeded");
    }
    rif_fail(message);
}

static int rif_allocation_compare(const void *left_pointer, const void *right_pointer) {
    const rif_allocation *left = (const rif_allocation *)left_pointer;
    const rif_allocation *right = (const rif_allocation *)right_pointer;
    uintptr_t a = (uintptr_t)left->memory;
    uintptr_t b = (uintptr_t)right->memory;
    return a < b ? -1 : a > b ? 1 : 0;
}

static size_t rif_find_allocation(void *pointer) {
    uintptr_t target = (uintptr_t)pointer;
    size_t lower = 0, upper = rif_allocation_count;
    while (lower < upper) {
        size_t middle = lower + (upper - lower) / 2;
        uintptr_t current = (uintptr_t)rif_allocations[middle].memory;
        if (current == target) return middle;
        if (current < target) lower = middle + 1;
        else upper = middle;
    }
    return SIZE_MAX;
}

static bool rif_mark_pointer(void *pointer) {
    size_t index = pointer == NULL ? SIZE_MAX : rif_find_allocation(pointer);
    if (index == SIZE_MAX || rif_allocations[index].marked) return false;
    rif_allocations[index].marked = true;
    return true;
}

static size_t rif_gc_queue_head = SIZE_MAX;
static size_t rif_gc_queue_tail = SIZE_MAX;

static void rif_gc_mark_object(rif_object *object) {
    size_t index = object == NULL ? SIZE_MAX : rif_find_allocation(object);
    if (index == SIZE_MAX || rif_allocations[index].marked) return;
    rif_allocations[index].marked = true;
    rif_allocations[index].pending_next = SIZE_MAX;
    if (rif_gc_queue_tail == SIZE_MAX) {
        rif_gc_queue_head = index;
    } else {
        rif_allocations[rif_gc_queue_tail].pending_next = index;
    }
    rif_gc_queue_tail = index;
}

static void rif_mark_value(rif_value value) {
    switch (value.kind) {
        case RIF_VALUE_INT:
            (void)rif_mark_pointer(value.as.integer.limbs);
            break;
        case RIF_VALUE_STRING:
            (void)rif_mark_pointer((void *)value.as.string);
            break;
        case RIF_VALUE_OBJECT:
            rif_gc_mark_object(value.as.object);
            break;
        case RIF_VALUE_FLOAT:
        case RIF_VALUE_BOOL:
            break;
    }
}

static void rif_gc_collect(void) {
#if RIF_NATIVE_GC_ENABLED
    rif_world_write_lock();
    if (rif_allocation_count == 0) {
        rif_allocations_since_gc = 0;
        rif_world_write_unlock();
        return;
    }
    qsort(
        rif_allocations,
        rif_allocation_count,
        sizeof(rif_allocation),
        rif_allocation_compare
    );
    for (size_t index = 0; index < rif_allocation_count; ++index) {
        rif_allocations[index].marked = false;
        rif_allocations[index].pending_next = SIZE_MAX;
    }
    rif_gc_queue_head = SIZE_MAX;
    rif_gc_queue_tail = SIZE_MAX;

    (void)rif_mark_pointer(rif_integer_constants);
    for (size_t index = 0; index < rif_integer_constant_count; ++index) {
        rif_mark_value((rif_value){
            .kind = RIF_VALUE_INT,
            .as.integer = rif_integer_constants[index].value
        });
    }

    for (rif_root_frame *frame = rif_root_top; frame != NULL; frame = frame->previous) {
        for (size_t index = 0; index < frame->count; ++index) {
            rif_root_slot slot = frame->slots[index];
            if (!slot.active) continue;
            switch (slot.kind) {
                case RIF_ROOT_INT:
                    rif_mark_value((rif_value){
                        .kind=RIF_VALUE_INT,
                        .as.integer=*(rif_bigint *)slot.address
                    });
                    break;
                case RIF_ROOT_FLOAT:
                case RIF_ROOT_BOOL:
                    break;
                case RIF_ROOT_STRING:
                    rif_mark_value((rif_value){
                        .kind=RIF_VALUE_STRING,
                        .as.string=*(const char **)slot.address
                    });
                    break;
                case RIF_ROOT_OBJECT:
                    rif_mark_value((rif_value){
                        .kind=RIF_VALUE_OBJECT,
                        .as.object=*(rif_object **)slot.address
                    });
                    break;
            }
        }
    }

    for (rif_task_scope *scope = rif_task_scope_top; scope != NULL; scope = scope->previous) {
        for (size_t index = 0; index < scope->count; ++index) {
            rif_gc_mark_object(scope->tasks[index]);
        }
    }
    for (rif_object *actor = rif_actor_registry_head; actor != NULL; actor = actor->as.actor->next_root) {
        rif_gc_mark_object(actor);
    }

    while (rif_gc_queue_head != SIZE_MAX) {
        size_t object_index = rif_gc_queue_head;
        rif_gc_queue_head = rif_allocations[object_index].pending_next;
        if (rif_gc_queue_head == SIZE_MAX) rif_gc_queue_tail = SIZE_MAX;
        rif_object *object = (rif_object *)rif_allocations[object_index].memory;
        if (object->kind == RIF_OBJECT_ARRAY) {
            (void)rif_mark_pointer(object->as.array.items);
            for (size_t index = 0; index < object->as.array.length; ++index) {
                rif_mark_value(object->as.array.items[index]);
            }
        } else if (object->kind == RIF_OBJECT_STRUCT) {
            (void)rif_mark_pointer((void *)object->as.record.names);
            (void)rif_mark_pointer((void *)object->as.record.types);
            (void)rif_mark_pointer(object->as.record.values);
            (void)rif_mark_pointer(object->as.record.initialized);
            for (size_t index = 0; index < object->as.record.count; ++index) {
                if (object->as.record.initialized[index]) {
                    rif_mark_value(object->as.record.values[index]);
                }
            }
        } else if (object->kind == RIF_OBJECT_ENUM) {
            (void)rif_mark_pointer((void *)object->as.enumeration.types);
            (void)rif_mark_pointer(object->as.enumeration.values);
            for (size_t index = 0; index < object->as.enumeration.count; ++index) {
                rif_mark_value(object->as.enumeration.values[index]);
            }
        } else if (object->kind == RIF_OBJECT_CLOSURE) {
            (void)rif_mark_pointer(object->as.closure.captures);
            for (size_t index = 0; index < object->as.closure.capture_count; ++index) {
                rif_mark_value(object->as.closure.captures[index]);
            }
        } else if (object->kind == RIF_OBJECT_TASK && object->as.task != NULL) {
            (void)rif_mark_pointer((void *)object->type_name);
            (void)rif_mark_pointer(object->as.task->arguments);
            for (size_t index = 0; index < object->as.task->argument_count; ++index) {
                rif_mark_value(object->as.task->arguments[index]);
            }
        } else if (object->kind == RIF_OBJECT_ACTOR && object->as.actor != NULL) {
            /* Actor type names are managed strings retained by the actor
             * object for runtime type checks and diagnostics. */
            (void)rif_mark_pointer((void *)object->type_name);
            rif_gc_mark_object(object->as.actor->state);
        }
    }

    size_t write_index = 0;
    size_t live_bytes = 0;
    for (size_t read_index = 0; read_index < rif_allocation_count; ++read_index) {
        rif_allocation item = rif_allocations[read_index];
        if (item.marked) {
            rif_allocations[write_index++] = item;
            live_bytes += item.size;
        } else {
            if (item.is_object) {
                rif_object *object = (rif_object *)item.memory;
                if (object->kind == RIF_OBJECT_TASK && object->as.task != NULL) {
                    rif_condition_destroy(&object->as.task->condition);
                    rif_mutex_destroy(&object->as.task->mutex);
                    free(object->as.task);
                } else if (object->kind == RIF_OBJECT_ACTOR && object->as.actor != NULL) {
                    rif_condition_destroy(&object->as.actor->idle_condition);
                    rif_mutex_destroy(&object->as.actor->mutex);
                    free(object->as.actor);
                }
            }
            free(item.memory);
        }
    }
    rif_allocation_count = write_index;
    rif_allocated_bytes = live_bytes;
    rif_allocations_since_gc = 0;
    ++rif_profile_gc_runs;
    rif_world_write_unlock();
#endif
}

static void rif_gc_safe_point(void) {
#if RIF_NATIVE_GC_ENABLED
    /* Parallel task functions are statically restricted to non-allocating scalar code. */
    if (rif_parallel_worker_active) return;
    if (rif_allocations_since_gc >= RIF_NATIVE_GC_THRESHOLD ||
        rif_allocated_bytes >= (RIF_NATIVE_MAX_ALLOC_BYTES * 3U) / 4U) {
        rif_gc_collect();
    }
#endif
}

static void rif_step(
    rif_root_frame *frame,
    const size_t *active_slots,
    size_t active_count,
    size_t source_line,
    size_t source_column
) {
    rif_current_source_line = source_line;
    rif_current_source_column = source_column;
    if (frame == NULL || rif_root_top != frame) {
        rif_fail("invalid native root frame at execution safe point");
    }
    for (size_t index = 0; index < frame->count; ++index) {
        frame->slots[index].active = false;
    }
    for (size_t index = 0; index < active_count; ++index) {
        if (active_slots[index] >= frame->count) {
            rif_fail("invalid native root slot index");
        }
        frame->slots[active_slots[index]].active = true;
    }
    if (rif_executed_steps >= RIF_NATIVE_MAX_STEPS) {
        rif_fail_limit("instruction budget", RIF_NATIVE_MAX_STEPS);
    }
    ++rif_executed_steps;
    rif_gc_safe_point();
}

static void rif_enter_function(
    rif_root_frame *frame,
    rif_root_slot *slots,
    size_t slot_count,
    bool is_main
) {
    if (is_main) {
        if (rif_call_depth != 0 || rif_root_top != NULL) {
            rif_fail("invalid native main-frame state");
        }
    } else if (rif_call_depth >= RIF_NATIVE_MAX_CALL_DEPTH) {
        rif_fail("function call-depth limit exceeded");
    }
    if (slot_count > RIF_NATIVE_MAX_STACK_DEPTH - rif_active_stack_slots) {
        rif_fail("native frame-slot stack budget exceeded");
    }
    frame->slots = slots;
    frame->count = slot_count;
    frame->previous = rif_root_top;
    rif_root_top = frame;
    rif_active_stack_slots += slot_count;
    ++rif_call_depth;
    size_t peak = atomic_load_explicit(&rif_peak_call_depth, memory_order_relaxed);
    while (rif_call_depth > peak &&
        !atomic_compare_exchange_weak_explicit(
            &rif_peak_call_depth, &peak, rif_call_depth,
            memory_order_relaxed, memory_order_relaxed
        )) { }
}

static void rif_leave_function(rif_root_frame *frame) {
    if (rif_call_depth == 0 || rif_root_top != frame) {
        rif_fail("invalid native call-frame state");
    }
    rif_root_top = frame->previous;
    if (rif_active_stack_slots < frame->count) {
        rif_fail("invalid native frame-slot accounting");
    }
    rif_active_stack_slots -= frame->count;
    --rif_call_depth;
}

static void rif_cleanup(void) {
    for (size_t index = 0; index < rif_allocation_count; ++index) {
        if (rif_allocations[index].is_object) {
            rif_object *object = (rif_object *)rif_allocations[index].memory;
            if (object->kind == RIF_OBJECT_TASK && object->as.task != NULL) {
                rif_condition_destroy(&object->as.task->condition);
                rif_mutex_destroy(&object->as.task->mutex);
                free(object->as.task);
            } else if (object->kind == RIF_OBJECT_ACTOR && object->as.actor != NULL) {
                rif_condition_destroy(&object->as.actor->idle_condition);
                rif_mutex_destroy(&object->as.actor->mutex);
                free(object->as.actor);
            }
        }
        free(rif_allocations[index].memory);
    }
    free(rif_allocations);
    rif_allocations = NULL;
    rif_allocation_count = 0;
    rif_allocation_capacity = 0;
    rif_allocated_bytes = 0;
}

static void *rif_alloc(size_t size) {
    if (size == 0) size = 1;
    if (size > RIF_NATIVE_MAX_ALLOC_BYTES - rif_allocated_bytes) {
        rif_fail("native live allocation limit exceeded");
    }
    void *memory = calloc(1, size);
    if (memory == NULL) rif_fail("native memory allocation failed");
    if (rif_allocation_count == rif_allocation_capacity) {
        size_t next_capacity = rif_allocation_capacity == 0 ? 64 : rif_allocation_capacity * 2;
        if (next_capacity < rif_allocation_capacity ||
            next_capacity > SIZE_MAX / sizeof(rif_allocation)) {
            free(memory);
            rif_fail("native allocation registry overflow");
        }
        rif_allocation *next = (rif_allocation *)realloc(
            rif_allocations, next_capacity * sizeof(rif_allocation)
        );
        if (next == NULL) {
            free(memory);
            rif_fail("native allocation registry exhausted");
        }
        rif_allocations = next;
        rif_allocation_capacity = next_capacity;
    }
    rif_allocations[rif_allocation_count++] = (rif_allocation){memory, size, false, false, SIZE_MAX};
    rif_allocated_bytes += size;
    if (rif_allocated_bytes > rif_peak_allocated_bytes) {
        rif_peak_allocated_bytes = rif_allocated_bytes;
    }
    ++rif_profile_allocation_events;
    ++rif_allocations_since_gc;
    return memory;
}


static void *rif_parallel_worker_loop(void *unused);

#if defined(_WIN32)
static DWORD WINAPI rif_parallel_worker_entry(LPVOID unused) {
    (void)rif_parallel_worker_loop((void *)unused);
    return 0;
}
#endif

static void rif_parallel_runtime_init(void) {
    if (rif_parallel_initialized) return;
    rif_mutex_init(&rif_job_mutex);
    rif_condition_init(&rif_job_condition);
    rif_parallel_stopping = false;
    size_t count = RIF_NATIVE_WORKER_COUNT;
    if (count == 0 || count > 64) rif_fail("invalid native worker pool size");
    rif_worker_threads = (rif_thread_t *)calloc(count, sizeof(rif_thread_t));
    if (rif_worker_threads == NULL) rif_fail("could not allocate native worker pool");
    rif_worker_thread_count = count;
    rif_parallel_initialized = true;
    size_t created = 0;
    for (; created < count; ++created) {
#if defined(_WIN32)
        rif_worker_threads[created] = CreateThread(
            NULL, 0, rif_parallel_worker_entry, NULL, 0, NULL
        );
        if (rif_worker_threads[created] == NULL) break;
#else
        if (pthread_create(
            &rif_worker_threads[created], NULL, rif_parallel_worker_loop, NULL
        ) != 0) break;
#endif
    }
    if (created != count) {
        rif_mutex_lock(&rif_job_mutex);
        rif_parallel_stopping = true;
        rif_condition_broadcast(&rif_job_condition);
        rif_mutex_unlock(&rif_job_mutex);
        for (size_t index = 0; index < created; ++index) {
#if defined(_WIN32)
            (void)WaitForSingleObject(rif_worker_threads[index], INFINITE);
            CloseHandle(rif_worker_threads[index]);
#else
            (void)pthread_join(rif_worker_threads[index], NULL);
#endif
        }
        rif_fail("could not create the complete native worker pool");
    }
    (void)atexit(rif_parallel_runtime_shutdown);
}

static void rif_parallel_submit(void (*entry)(void *), void *argument) {
    if (!rif_parallel_initialized || entry == NULL) {
        rif_fail("native parallel worker pool is not initialized");
    }
    rif_job *job = (rif_job *)malloc(sizeof(rif_job));
    if (job == NULL) rif_fail("could not allocate native worker job");
    job->entry = entry;
    job->argument = argument;
    job->next = NULL;
    rif_mutex_lock(&rif_job_mutex);
    if (rif_parallel_stopping) {
        rif_mutex_unlock(&rif_job_mutex);
        free(job);
        rif_fail("native worker pool is shutting down");
    }
    if (rif_job_tail == NULL) rif_job_head = job;
    else rif_job_tail->next = job;
    rif_job_tail = job;
    rif_condition_signal(&rif_job_condition);
    rif_mutex_unlock(&rif_job_mutex);
}

static void *rif_parallel_worker_loop(void *unused) {
    (void)unused;
    for (;;) {
        rif_mutex_lock(&rif_job_mutex);
        while (rif_job_head == NULL && !rif_parallel_stopping) {
            rif_condition_wait(&rif_job_condition, &rif_job_mutex);
        }
        if (rif_job_head == NULL && rif_parallel_stopping) {
            rif_mutex_unlock(&rif_job_mutex);
            break;
        }
        rif_job *job = rif_job_head;
        rif_job_head = job->next;
        if (rif_job_head == NULL) rif_job_tail = NULL;
        rif_mutex_unlock(&rif_job_mutex);
        job->entry(job->argument);
        free(job);
    }
    return NULL;
}

static void rif_parallel_runtime_shutdown(void) {
    if (!rif_parallel_initialized) return;
    rif_mutex_lock(&rif_job_mutex);
    rif_parallel_stopping = true;
    rif_condition_broadcast(&rif_job_condition);
    rif_mutex_unlock(&rif_job_mutex);
    for (size_t index = 0; index < rif_worker_thread_count; ++index) {
#if defined(_WIN32)
        (void)WaitForSingleObject(rif_worker_threads[index], INFINITE);
        CloseHandle(rif_worker_threads[index]);
#else
        (void)pthread_join(rif_worker_threads[index], NULL);
#endif
    }
    free(rif_worker_threads);
    rif_worker_threads = NULL;
    rif_worker_thread_count = 0;
    rif_job *job = rif_job_head;
    while (job != NULL) {
        rif_job *next = job->next;
        free(job);
        job = next;
    }
    rif_job_head = rif_job_tail = NULL;
    rif_condition_destroy(&rif_job_condition);
    rif_mutex_destroy(&rif_job_mutex);
    rif_parallel_initialized = false;
}

static const rif_value *rif_task_arguments(rif_object *object) {
    if (object == NULL || object->kind != RIF_OBJECT_TASK || object->as.task == NULL) {
        rif_fail("invalid native Task<T> handle");
    }
    return object->as.task->arguments;
}

static void rif_task_complete(rif_object *object, rif_value result) {
    if (object == NULL || object->kind != RIF_OBJECT_TASK || object->as.task == NULL) {
        rif_fail("invalid native task completion handle");
    }
    rif_task_data *task = object->as.task;
    rif_mutex_lock(&task->mutex);
    if (!task->completed) {
        task->result = result;
        task->completed = true;
        rif_condition_broadcast(&task->condition);
    }
    rif_mutex_unlock(&task->mutex);
}

static void rif_task_fail_worker(rif_object *object, const char *message) {
    rif_task_data *task = object->as.task;
    rif_mutex_lock(&task->mutex);
    if (!task->completed) {
        (void)snprintf(task->error, sizeof(task->error), "%s", message);
        task->completed = true;
        rif_condition_broadcast(&task->condition);
    }
    rif_mutex_unlock(&task->mutex);
}

static void rif_task_dispatch(void *argument) {
    rif_object *object = (rif_object *)argument;
    if (object == NULL || object->kind != RIF_OBJECT_TASK || object->as.task == NULL) return;
    rif_task_data *task = object->as.task;
    rif_mutex_lock(&task->mutex);
    if (task->cancelled) {
        task->completed = true;
        rif_condition_broadcast(&task->condition);
        rif_mutex_unlock(&task->mutex);
        return;
    }
    task->started = true;
    rif_mutex_unlock(&task->mutex);

    size_t active = atomic_fetch_add_explicit(
        &rif_parallel_active_workers, 1, memory_order_relaxed
    ) + 1;
    size_t peak = atomic_load_explicit(&rif_parallel_peak_workers, memory_order_relaxed);
    while (active > peak &&
        !atomic_compare_exchange_weak_explicit(
            &rif_parallel_peak_workers, &peak, active,
            memory_order_relaxed, memory_order_relaxed
        )) { }

    rif_parallel_worker_active = true;
    rif_parallel_worker_error[0] = '\0';
    rif_call_depth = 0;
    rif_active_stack_slots = 0;
    rif_executed_steps = 0;
    rif_current_source_line = 0;
    rif_current_source_column = 0;
    rif_root_top = NULL;
    if (setjmp(rif_parallel_worker_jump) == 0) {
        task->entry(object);
    } else {
        rif_task_fail_worker(object, rif_parallel_worker_error);
        rif_root_top = NULL;
        rif_call_depth = 0;
        rif_active_stack_slots = 0;
    }
    rif_parallel_worker_active = false;
    atomic_fetch_sub_explicit(&rif_parallel_active_workers, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&rif_parallel_completed_tasks, 1, memory_order_relaxed);
}

static void rif_task_scope_enter(void) {
    rif_task_scope *scope = (rif_task_scope *)calloc(1, sizeof(rif_task_scope));
    if (scope == NULL) rif_fail("could not allocate native task scope");
    scope->previous = rif_task_scope_top;
    rif_task_scope_top = scope;
}

static void rif_task_scope_register(rif_object *object) {
    rif_task_scope *scope = rif_task_scope_top;
    if (scope == NULL) rif_fail("native task spawn requires an active scope");
    if (scope->count >= RIF_NATIVE_MAX_TASKS) {
        rif_fail_limit("native task count", RIF_NATIVE_MAX_TASKS);
    }
    if (scope->count == scope->capacity) {
        size_t next = scope->capacity == 0 ? 4 : scope->capacity * 2;
        if (next < scope->capacity || next > SIZE_MAX / sizeof(rif_object *)) {
            rif_fail("native task scope capacity overflow");
        }
        rif_object **items = (rif_object **)realloc(scope->tasks, next * sizeof(rif_object *));
        if (items == NULL) rif_fail("native task scope allocation failed");
        scope->tasks = items;
        scope->capacity = next;
    }
    scope->tasks[scope->count++] = object;
}

static rif_object *rif_task_spawn(
    rif_task_entry entry,
    const rif_value *arguments,
    size_t argument_count,
    const char *result_type
) {
    if (entry == NULL || result_type == NULL) rif_fail("invalid native task metadata");
    if (rif_task_scope_top == NULL) rif_fail("native task spawn requires an active scope");
    rif_parallel_runtime_init();
    char rendered_type[64];
    int written = snprintf(rendered_type, sizeof(rendered_type), "Task<%s>", result_type);
    if (written < 0 || (size_t)written >= sizeof(rendered_type)) {
        rif_fail("native task result type is too long");
    }
    char *stable_type_name = (char *)rif_alloc(strlen(rendered_type) + 1);
    strcpy(stable_type_name, rendered_type);
    rif_object *object = rif_object_new(RIF_OBJECT_TASK, stable_type_name);
    rif_task_data *task = (rif_task_data *)calloc(1, sizeof(rif_task_data));
    if (task == NULL) rif_fail("could not allocate native task state");
    rif_mutex_init(&task->mutex);
    rif_condition_init(&task->condition);
    task->entry = entry;
    task->argument_count = argument_count;
    task->arguments = argument_count == 0 ? NULL :
        (rif_value *)rif_alloc(argument_count * sizeof(rif_value));
    if (argument_count != 0) {
        if (arguments == NULL) rif_fail("native task arguments are missing");
        memcpy(task->arguments, arguments, argument_count * sizeof(rif_value));
    }
    task->result.kind = RIF_VALUE_BOOL;
    task->result.as.boolean = false;
    object->as.task = task;
    rif_task_scope_register(object);
    rif_parallel_submit(rif_task_dispatch, object);
    return object;
}

static void rif_task_wait(rif_object *object) {
    if (object == NULL || object->kind != RIF_OBJECT_TASK || object->as.task == NULL) {
        rif_fail("await requires a valid native Task<T> handle");
    }
    rif_task_data *task = object->as.task;
    rif_mutex_lock(&task->mutex);
    while (!task->completed) rif_condition_wait(&task->condition, &task->mutex);
    char error[256];
    (void)snprintf(error, sizeof(error), "%s", task->error);
    bool cancelled = task->cancelled && !task->started;
    rif_mutex_unlock(&task->mutex);
    if (error[0] != '\0') {
        char message[320];
        (void)snprintf(message, sizeof(message), "Native task failed: %s", error);
        rif_fail(message);
    }
    if (cancelled) rif_fail("Native task was cancelled before execution.");
}

static rif_value rif_task_result(rif_object *object) {
    if (object == NULL || object->kind != RIF_OBJECT_TASK || object->as.task == NULL) {
        rif_fail("await requires a valid native Task<T> handle");
    }
    rif_task_data *task = object->as.task;
    rif_mutex_lock(&task->mutex);
    rif_value result = task->result;
    rif_mutex_unlock(&task->mutex);
    return result;
}

static void rif_task_cancel(rif_object *object) {
    if (object == NULL || object->kind != RIF_OBJECT_TASK || object->as.task == NULL) {
        rif_fail("cancel requires a valid native Task<T> handle");
    }
    rif_task_data *task = object->as.task;
    rif_mutex_lock(&task->mutex);
    if (!task->started && !task->completed) task->cancelled = true;
    rif_mutex_unlock(&task->mutex);
}

static void rif_task_scope_exit(void) {
    rif_task_scope *scope = rif_task_scope_top;
    if (scope == NULL) rif_fail("native task scope stack underflow");
    char first_error[256] = "";
    for (size_t index = 0; index < scope->count; ++index) {
        rif_task_data *task = scope->tasks[index]->as.task;
        rif_mutex_lock(&task->mutex);
        while (!task->completed) rif_condition_wait(&task->condition, &task->mutex);
        if (first_error[0] == '\0' && task->error[0] != '\0') {
            (void)snprintf(first_error, sizeof(first_error), "%s", task->error);
        }
        rif_mutex_unlock(&task->mutex);
    }
    rif_task_scope_top = scope->previous;
    free(scope->tasks);
    free(scope);
    if (first_error[0] != '\0') {
        char message[320];
        (void)snprintf(message, sizeof(message), "Native task scope failed: %s", first_error);
        rif_fail(message);
    }
}


static rif_object *rif_actor_spawn(
    const char *actor_type,
    rif_object *state,
    rif_actor_handler_entry handler
) {
    if (actor_type == NULL || state == NULL || handler == NULL ||
        state->kind != RIF_OBJECT_STRUCT) {
        rif_fail("invalid native actor construction metadata");
    }
    if (rif_actor_registry_count >= RIF_NATIVE_MAX_ACTORS) {
        rif_fail_limit("native actor count", RIF_NATIVE_MAX_ACTORS);
    }
    rif_parallel_runtime_init();
    size_t type_length = strlen(actor_type);
    char *stable_type = (char *)rif_alloc(type_length + 1);
    memcpy(stable_type, actor_type, type_length + 1);
    rif_object *object = rif_object_new(RIF_OBJECT_ACTOR, stable_type);
    rif_actor_data *actor = (rif_actor_data *)calloc(1, sizeof(rif_actor_data));
    if (actor == NULL) rif_fail("could not allocate native actor state");
    actor->state = state;
    actor->handler = handler;
    rif_mutex_init(&actor->mutex);
    rif_condition_init(&actor->idle_condition);
    object->as.actor = actor;
    actor->next_root = rif_actor_registry_head;
    rif_actor_registry_head = object;
    ++rif_actor_registry_count;
    return object;
}

static rif_actor_message *rif_actor_message_new(
    const char *method,
    const rif_value *arguments,
    size_t count,
    bool expects_reply
) {
    if (method == NULL || *method == '\0' || count > 256 ||
        (count != 0 && arguments == NULL)) {
        rif_fail("invalid native actor message");
    }
    rif_actor_message *message = (rif_actor_message *)calloc(1, sizeof(rif_actor_message));
    if (message == NULL) rif_fail("could not allocate native actor message");
    size_t method_length = strlen(method);
    message->method = (char *)malloc(method_length + 1);
    if (message->method == NULL) {
        free(message);
        rif_fail("could not allocate native actor message name");
    }
    memcpy(message->method, method, method_length + 1);
    message->argument_count = count;
    message->expects_reply = expects_reply;
    if (count != 0) {
        message->arguments = (rif_value *)malloc(count * sizeof(rif_value));
        if (message->arguments == NULL) {
            free(message->method);
            free(message);
            rif_fail("could not allocate native actor message arguments");
        }
        memcpy(message->arguments, arguments, count * sizeof(rif_value));
    }
    rif_mutex_init(&message->mutex);
    rif_condition_init(&message->condition);
    return message;
}

static void rif_actor_message_destroy(rif_actor_message *message) {
    if (message == NULL) return;
    rif_condition_destroy(&message->condition);
    rif_mutex_destroy(&message->mutex);
    free(message->arguments);
    free(message->method);
    free(message);
}

static void rif_actor_finish_message(
    rif_actor_message *message,
    rif_value reply,
    bool has_reply,
    const char *error
) {
    rif_mutex_lock(&message->mutex);
    if (error != NULL) {
        (void)snprintf(message->error, sizeof(message->error), "%s", error);
    } else if (has_reply) {
        message->reply = reply;
    }
    message->done = true;
    rif_condition_broadcast(&message->condition);
    rif_mutex_unlock(&message->mutex);
}

static void rif_actor_dispatch(void *argument) {
    rif_object *object = (rif_object *)argument;
    if (object == NULL || object->kind != RIF_OBJECT_ACTOR || object->as.actor == NULL) return;
    rif_actor_data *actor = object->as.actor;
    size_t active = atomic_fetch_add_explicit(
        &rif_parallel_active_workers, 1, memory_order_relaxed
    ) + 1;
    size_t peak = atomic_load_explicit(&rif_parallel_peak_workers, memory_order_relaxed);
    while (active > peak &&
        !atomic_compare_exchange_weak_explicit(
            &rif_parallel_peak_workers, &peak, active,
            memory_order_relaxed, memory_order_relaxed
        )) { }
    rif_parallel_worker_active = true;
    for (;;) {
        rif_mutex_lock(&actor->mutex);
        rif_actor_message *message = actor->head;
        if (message == NULL) {
            actor->busy = false;
            rif_condition_broadcast(&actor->idle_condition);
            rif_mutex_unlock(&actor->mutex);
            break;
        }
        actor->head = message->next;
        if (actor->head == NULL) actor->tail = NULL;
        rif_mutex_unlock(&actor->mutex);

        /* The sender may destroy a completed request immediately after the
         * condition signal. Snapshot ownership before publishing completion;
         * the worker must not read the message again after finish_message(). */
        const bool expects_reply = message->expects_reply;
        rif_value reply = rif_box_bool(false);
        bool has_reply = false;
        rif_parallel_worker_error[0] = '\0';
        rif_call_depth = 0;
        rif_active_stack_slots = 0;
        rif_executed_steps = 0;
        rif_current_source_line = 0;
        rif_current_source_column = 0;
        rif_root_top = NULL;
        rif_world_read_lock();
        int failed = setjmp(rif_parallel_worker_jump);
        if (failed == 0) {
            actor->handler(
                object, message->method, message->arguments,
                message->argument_count, &reply, &has_reply
            );
        }
        rif_world_read_unlock();

        if (failed != 0) {
            rif_root_top = NULL;
            rif_call_depth = 0;
            rif_active_stack_slots = 0;
            rif_mutex_lock(&actor->mutex);
            actor->failed = true;
            (void)snprintf(actor->error, sizeof(actor->error), "%s", rif_parallel_worker_error);
            rif_mutex_unlock(&actor->mutex);
            rif_actor_finish_message(message, rif_box_bool(false), false, rif_parallel_worker_error);
            if (!expects_reply) rif_actor_message_destroy(message);

            /* Fail every queued request consistently after actor failure. */
            rif_mutex_lock(&actor->mutex);
            rif_actor_message *pending = actor->head;
            actor->head = actor->tail = NULL;
            actor->busy = false;
            rif_condition_broadcast(&actor->idle_condition);
            rif_mutex_unlock(&actor->mutex);
            while (pending != NULL) {
                rif_actor_message *next = pending->next;
                const bool pending_expects_reply = pending->expects_reply;
                rif_actor_finish_message(pending, rif_box_bool(false), false, actor->error);
                if (!pending_expects_reply) rif_actor_message_destroy(pending);
                pending = next;
            }
            break;
        }

        rif_actor_finish_message(message, reply, has_reply, NULL);
        if (!expects_reply) rif_actor_message_destroy(message);
    }
    rif_parallel_worker_active = false;
    atomic_fetch_sub_explicit(&rif_parallel_active_workers, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&rif_parallel_completed_actor_jobs, 1, memory_order_relaxed);
}

static void rif_actor_enqueue(
    rif_object *object,
    rif_actor_message *message
) {
    if (object == NULL || object->kind != RIF_OBJECT_ACTOR || object->as.actor == NULL) {
        rif_fail("actor operation requires a valid Actor<T> reference");
    }
    rif_actor_data *actor = object->as.actor;
    bool schedule = false;
    rif_mutex_lock(&actor->mutex);
    if (actor->failed) {
        char detail[256];
        (void)snprintf(detail, sizeof(detail), "%s", actor->error);
        rif_mutex_unlock(&actor->mutex);
        rif_actor_message_destroy(message);
        char diagnostic[320];
        (void)snprintf(diagnostic, sizeof(diagnostic), "Native actor has failed: %s", detail);
        rif_fail(diagnostic);
    }
    size_t queued = 0;
    for (rif_actor_message *item = actor->head; item != NULL; item = item->next) ++queued;
    if (queued >= RIF_NATIVE_MAX_ACTOR_MAILBOX) {
        rif_mutex_unlock(&actor->mutex);
        rif_actor_message_destroy(message);
        rif_fail_limit("native actor mailbox", RIF_NATIVE_MAX_ACTOR_MAILBOX);
    }
    if (actor->tail == NULL) actor->head = message;
    else actor->tail->next = message;
    actor->tail = message;
    if (!actor->busy) {
        actor->busy = true;
        schedule = true;
    }
    rif_mutex_unlock(&actor->mutex);
    if (schedule) rif_parallel_submit(rif_actor_dispatch, object);
}


static void rif_actor_drain_all(void) {
    for (rif_object *object = rif_actor_registry_head; object != NULL;
         object = object->as.actor->next_root) {
        rif_actor_data *actor = object->as.actor;
        rif_mutex_lock(&actor->mutex);
        while (actor->busy || actor->head != NULL) {
            rif_condition_wait(&actor->idle_condition, &actor->mutex);
        }
        char error[256];
        (void)snprintf(error, sizeof(error), "%s", actor->error);
        bool failed = actor->failed;
        rif_mutex_unlock(&actor->mutex);
        if (failed) {
            char diagnostic[320];
            (void)snprintf(diagnostic, sizeof(diagnostic), "Native actor failed: %s", error);
            rif_fail(diagnostic);
        }
    }
}

static void rif_actor_send(
    rif_object *object,
    const char *method,
    const rif_value *arguments,
    size_t count
) {
    rif_actor_message *message = rif_actor_message_new(method, arguments, count, false);
    rif_actor_enqueue(object, message);
}

static rif_value rif_actor_ask(
    rif_object *object,
    const char *method,
    const rif_value *arguments,
    size_t count
) {
    if (rif_parallel_worker_active) {
        rif_fail("native actor handler cannot synchronously ask another actor; use send instead");
    }
    rif_actor_message *message = rif_actor_message_new(method, arguments, count, true);
    rif_actor_enqueue(object, message);
    rif_mutex_lock(&message->mutex);
    while (!message->done) rif_condition_wait(&message->condition, &message->mutex);
    char error[256];
    (void)snprintf(error, sizeof(error), "%s", message->error);
    rif_value reply = message->reply;
    rif_mutex_unlock(&message->mutex);
    rif_actor_message_destroy(message);
    if (error[0] != '\0') {
        char diagnostic[320];
        (void)snprintf(diagnostic, sizeof(diagnostic), "Native actor message failed: %s", error);
        rif_fail(diagnostic);
    }
    return reply;
}

static size_t rif_i_bit_length(const rif_bigint *value) {
    if (value->length == 0) return 0;
    uint32_t top = value->limbs[value->length - 1];
    size_t bits = 0;
    while (top != 0) {
        ++bits;
        top >>= 1;
    }
    return (value->length - 1) * 32 + bits;
}

static void rif_i_check_limit(const rif_bigint *value) {
    if (rif_i_bit_length(value) > RIF_NATIVE_MAX_INTEGER_BITS) {
        rif_fail_limit("integer bit limit", RIF_NATIVE_MAX_INTEGER_BITS);
    }
}

static rif_bigint rif_i_zero(void) {
    rif_bigint result = {0, 0, NULL};
    return result;
}

static rif_bigint rif_i_normalize(rif_bigint value) {
    while (value.length > 0 && value.limbs[value.length - 1] == 0) {
        --value.length;
    }
    if (value.length == 0) value.sign = 0;
    rif_i_check_limit(&value);
    return value;
}

static rif_bigint rif_i_parse_decimal(const char *text) {
    if (text == NULL || *text == '\0') rif_fail("invalid integer constant");
    size_t length = strlen(text);
    if (length > 302000) rif_fail("integer constant exceeds the 1000000-bit limit");
    size_t capacity = length / 8 + 2;
    uint32_t *limbs = (uint32_t *)rif_alloc(capacity * sizeof(uint32_t));
    size_t used = 0;
    size_t index = 0;
    int sign = 1;
    if (text[index] == '-' || text[index] == '+') {
        if (text[index] == '-') sign = -1;
        ++index;
    }
    if (index == length) rif_fail("invalid integer constant");
    for (; index < length; ++index) {
        unsigned char character = (unsigned char)text[index];
        if (character < '0' || character > '9') rif_fail("invalid integer constant");
        uint64_t carry = (uint64_t)(character - '0');
        for (size_t limb = 0; limb < used; ++limb) {
            uint64_t current = (uint64_t)limbs[limb] * 10 + carry;
            limbs[limb] = (uint32_t)current;
            carry = current >> 32;
        }
        if (carry != 0) {
            if (used >= capacity) rif_fail("integer constant exceeds the 1000000-bit limit");
            limbs[used++] = (uint32_t)carry;
        }
    }
    rif_bigint result = {sign, used, limbs};
    return rif_i_normalize(result);
}

static rif_bigint rif_i_from_decimal(const char *text) {
    if (text == NULL) rif_fail("invalid integer constant");
    for (size_t index = 0; index < rif_integer_constant_count; ++index) {
        if (strcmp(rif_integer_constants[index].text, text) == 0) {
            return rif_integer_constants[index].value;
        }
    }
    rif_bigint value = rif_i_parse_decimal(text);
    if (rif_integer_constant_count == rif_integer_constant_capacity) {
        size_t next = rif_integer_constant_capacity == 0
            ? 32 : rif_integer_constant_capacity * 2;
        if (next < rif_integer_constant_capacity ||
            next > SIZE_MAX / sizeof(rif_integer_constant)) {
            rif_fail("integer constant cache overflow");
        }
        rif_integer_constant *replacement = (rif_integer_constant *)rif_alloc(
            next * sizeof(rif_integer_constant)
        );
        if (rif_integer_constant_count != 0) {
            memcpy(
                replacement,
                rif_integer_constants,
                rif_integer_constant_count * sizeof(rif_integer_constant)
            );
        }
        rif_integer_constants = replacement;
        rif_integer_constant_capacity = next;
    }
    rif_integer_constants[rif_integer_constant_count++] =
        (rif_integer_constant){text, value};
    return value;
}

static int rif_i_cmp_abs(const rif_bigint *left, const rif_bigint *right) {
    if (left->length != right->length) return left->length < right->length ? -1 : 1;
    for (size_t index = left->length; index > 0; --index) {
        uint32_t a = left->limbs[index - 1];
        uint32_t b = right->limbs[index - 1];
        if (a != b) return a < b ? -1 : 1;
    }
    return 0;
}

static int rif_i_cmp(const rif_bigint *left, const rif_bigint *right) {
    if (left->sign != right->sign) return left->sign < right->sign ? -1 : 1;
    if (left->sign == 0) return 0;
    int magnitude = rif_i_cmp_abs(left, right);
    return left->sign > 0 ? magnitude : -magnitude;
}

static rif_bigint rif_i_add_abs(const rif_bigint *left, const rif_bigint *right) {
    size_t count = left->length > right->length ? left->length : right->length;
    uint32_t *limbs = (uint32_t *)rif_alloc((count + 1) * sizeof(uint32_t));
    uint64_t carry = 0;
    for (size_t index = 0; index < count; ++index) {
        uint64_t a = index < left->length ? left->limbs[index] : 0;
        uint64_t b = index < right->length ? right->limbs[index] : 0;
        uint64_t sum = a + b + carry;
        limbs[index] = (uint32_t)sum;
        carry = sum >> 32;
    }
    if (carry != 0) limbs[count++] = (uint32_t)carry;
    rif_bigint result = {1, count, limbs};
    return rif_i_normalize(result);
}

static rif_bigint rif_i_sub_abs(const rif_bigint *larger, const rif_bigint *smaller) {
    uint32_t *limbs = (uint32_t *)rif_alloc(larger->length * sizeof(uint32_t));
    uint64_t borrow = 0;
    for (size_t index = 0; index < larger->length; ++index) {
        uint64_t a = larger->limbs[index];
        uint64_t b = (index < smaller->length ? smaller->limbs[index] : 0) + borrow;
        limbs[index] = (uint32_t)(a - b);
        borrow = a < b ? 1 : 0;
    }
    rif_bigint result = {1, larger->length, limbs};
    return rif_i_normalize(result);
}

static rif_bigint rif_i_add(rif_bigint left, rif_bigint right) {
    if (left.sign == 0) return right;
    if (right.sign == 0) return left;
    if (left.sign == right.sign) {
        rif_bigint result = rif_i_add_abs(&left, &right);
        result.sign = left.sign;
        return result;
    }
    int order = rif_i_cmp_abs(&left, &right);
    if (order == 0) return rif_i_zero();
    rif_bigint result = order > 0
        ? rif_i_sub_abs(&left, &right)
        : rif_i_sub_abs(&right, &left);
    result.sign = order > 0 ? left.sign : right.sign;
    return result;
}

static rif_bigint rif_i_neg(rif_bigint value) {
    value.sign = -value.sign;
    return value;
}

static rif_bigint rif_i_sub(rif_bigint left, rif_bigint right) {
    return rif_i_add(left, rif_i_neg(right));
}

static rif_bigint rif_i_mul(rif_bigint left, rif_bigint right) {
    if (left.sign == 0 || right.sign == 0) return rif_i_zero();
    if (left.length > RIF_NATIVE_MAX_INTEGER_BITS / 32 + 1 ||
        right.length > RIF_NATIVE_MAX_INTEGER_BITS / 32 + 1) {
        rif_fail_limit("integer bit limit", RIF_NATIVE_MAX_INTEGER_BITS);
    }
    size_t count = left.length + right.length;
    uint32_t *limbs = (uint32_t *)rif_alloc(count * sizeof(uint32_t));
    for (size_t i = 0; i < left.length; ++i) {
        uint64_t carry = 0;
        for (size_t j = 0; j < right.length; ++j) {
            uint64_t current = (uint64_t)left.limbs[i] * right.limbs[j]
                + limbs[i + j] + carry;
            limbs[i + j] = (uint32_t)current;
            carry = current >> 32;
        }
        size_t position = i + right.length;
        while (carry != 0 && position < count) {
            uint64_t current = (uint64_t)limbs[position] + carry;
            limbs[position++] = (uint32_t)current;
            carry = current >> 32;
        }
    }
    rif_bigint result = {left.sign * right.sign, count, limbs};
    return rif_i_normalize(result);
}

static unsigned rif_i_clz32(uint32_t value) {
    unsigned bits = 0;
    if (value == 0) return 32;
    while ((value & UINT32_C(0x80000000)) == 0) {
        ++bits;
        value <<= 1;
    }
    return bits;
}

static rif_bigint rif_i_mod_abs(const rif_bigint *dividend, const rif_bigint *divisor) {
    if (divisor->length == 0) rif_fail("modulo by zero");
    int order = rif_i_cmp_abs(dividend, divisor);
    if (order < 0) {
        rif_bigint copy = *dividend;
        copy.sign = copy.length == 0 ? 0 : 1;
        return copy;
    }
    if (divisor->length == 1) {
        uint64_t remainder = 0;
        uint32_t d = divisor->limbs[0];
        for (size_t index = dividend->length; index > 0; --index) {
            uint64_t current = (remainder << 32) | dividend->limbs[index - 1];
            remainder = current % d;
        }
        if (remainder == 0) return rif_i_zero();
        uint32_t *limbs = (uint32_t *)rif_alloc(sizeof(uint32_t));
        limbs[0] = (uint32_t)remainder;
        rif_bigint result = {1, 1, limbs};
        return result;
    }

    size_t n = divisor->length;
    size_t m = dividend->length - n;
    unsigned shift = rif_i_clz32(divisor->limbs[n - 1]);
    uint32_t *normalized_divisor = (uint32_t *)rif_alloc(n * sizeof(uint32_t));
    uint32_t *normalized_dividend = (uint32_t *)rif_alloc((dividend->length + 1) * sizeof(uint32_t));
    uint64_t carry = 0;
    for (size_t index = 0; index < n; ++index) {
        uint64_t current = ((uint64_t)divisor->limbs[index] << shift) | carry;
        normalized_divisor[index] = (uint32_t)current;
        carry = current >> 32;
    }
    carry = 0;
    for (size_t index = 0; index < dividend->length; ++index) {
        uint64_t current = ((uint64_t)dividend->limbs[index] << shift) | carry;
        normalized_dividend[index] = (uint32_t)current;
        carry = current >> 32;
    }
    normalized_dividend[dividend->length] = (uint32_t)carry;

    for (size_t offset = m + 1; offset > 0; --offset) {
        size_t j = offset - 1;
        uint64_t numerator = ((uint64_t)normalized_dividend[j + n] << 32)
            | normalized_dividend[j + n - 1];
        uint64_t qhat = numerator / normalized_divisor[n - 1];
        uint64_t rhat = numerator % normalized_divisor[n - 1];
        if (qhat >= RIF_NATIVE_BIG_BASE) {
            qhat = RIF_NATIVE_BIG_BASE - 1;
            rhat = numerator - qhat * normalized_divisor[n - 1];
        }
        while (n > 1 && rhat < RIF_NATIVE_BIG_BASE &&
            qhat * normalized_divisor[n - 2] >
                (rhat << 32) + normalized_dividend[j + n - 2]) {
            --qhat;
            rhat += normalized_divisor[n - 1];
        }

        uint64_t borrow = 0;
        for (size_t index = 0; index < n; ++index) {
            uint64_t product = qhat * normalized_divisor[index] + borrow;
            uint32_t low = (uint32_t)product;
            borrow = product >> 32;
            if (normalized_dividend[j + index] < low) ++borrow;
            normalized_dividend[j + index] -= low;
        }
        bool underflow = (uint64_t)normalized_dividend[j + n] < borrow;
        normalized_dividend[j + n] = (uint32_t)(
            (uint64_t)normalized_dividend[j + n] - borrow
        );
        if (underflow) {
            uint64_t add_carry = 0;
            for (size_t index = 0; index < n; ++index) {
                uint64_t sum = (uint64_t)normalized_dividend[j + index]
                    + normalized_divisor[index] + add_carry;
                normalized_dividend[j + index] = (uint32_t)sum;
                add_carry = sum >> 32;
            }
            normalized_dividend[j + n] =
                (uint32_t)((uint64_t)normalized_dividend[j + n] + add_carry);
        }
    }

    uint32_t *remainder_limbs = (uint32_t *)rif_alloc(n * sizeof(uint32_t));
    if (shift == 0) {
        memcpy(remainder_limbs, normalized_dividend, n * sizeof(uint32_t));
    } else {
        uint32_t upper = 0;
        for (size_t index = n; index > 0; --index) {
            uint32_t current = normalized_dividend[index - 1];
            remainder_limbs[index - 1] = (current >> shift) |
                ((uint64_t)upper << (32 - shift));
            upper = current & ((UINT32_C(1) << shift) - 1);
        }
    }
    rif_bigint result = {1, n, remainder_limbs};
    return rif_i_normalize(result);
}

static rif_bigint rif_i_mod(rif_bigint left, rif_bigint right) {
    if (right.sign == 0) rif_fail("modulo by zero");
    if (left.sign == 0) return rif_i_zero();
    rif_bigint remainder = rif_i_mod_abs(&left, &right);
    if (remainder.sign == 0) return remainder;
    if (left.sign != right.sign) {
        rif_bigint divisor_abs = right;
        divisor_abs.sign = 1;
        remainder = rif_i_sub(divisor_abs, remainder);
    }
    remainder.sign = right.sign;
    return remainder;
}

static char *rif_i_to_string(rif_bigint value);

static double rif_i_to_double(rif_bigint value) {
    if (value.length == 0) return value.sign < 0 ? -0.0 : 0.0;
    char *decimal = rif_i_to_string(value);
    errno = 0;
    char *end = NULL;
    double result = strtod(decimal, &end);
    if (end == decimal || *end != '\0' || errno == ERANGE || !isfinite(result)) {
        rif_fail("integer cannot be represented as a finite float");
    }
    return result;
}

static rif_bigint rif_i_from_size(size_t value) {
    if (value == 0) return rif_i_zero();
    size_t count = 1;
#if SIZE_MAX > UINT32_MAX
    if (value > UINT32_MAX) count = 2;
#endif
    uint32_t *limbs = (uint32_t *)rif_alloc(count * sizeof(uint32_t));
    limbs[0] = (uint32_t)value;
#if SIZE_MAX > UINT32_MAX
    if (count == 2) limbs[1] = (uint32_t)(value >> 32);
#endif
    rif_bigint result = {1, count, limbs};
    return result;
}

static size_t rif_i_to_size(rif_bigint value, const char *purpose) {
    if (value.sign < 0 || value.length > 2) rif_fail(purpose);
    uint64_t converted = value.length == 0 ? 0 : value.limbs[0];
    if (value.length > 1) converted |= (uint64_t)value.limbs[1] << 32;
    if (converted > (uint64_t)SIZE_MAX) rif_fail(purpose);
    return (size_t)converted;
}

static char *rif_i_to_string(rif_bigint value) {
    if (value.length == 0) {
        char *zero = (char *)rif_alloc(2);
        zero[0] = '0'; zero[1] = '\0';
        return zero;
    }
    uint32_t *copy = (uint32_t *)rif_alloc(value.length * sizeof(uint32_t));
    memcpy(copy, value.limbs, value.length * sizeof(uint32_t));
    size_t capacity = (rif_i_bit_length(&value) * 30103) / 100000 + 4;
    char *result = (char *)rif_alloc(capacity);
    size_t position = capacity;
    result[--position] = '\0';
    while (value.length > 0) {
        uint64_t remainder = 0;
        for (size_t index = value.length; index > 0; --index) {
            uint64_t current = (remainder << 32) | copy[index - 1];
            copy[index - 1] = (uint32_t)(current / UINT64_C(1000000000));
            remainder = current % UINT64_C(1000000000);
        }
        while (value.length > 0 && copy[value.length - 1] == 0) --value.length;
        char block[16];
        int digits = snprintf(block, sizeof(block), value.length == 0 ? "%" PRIu64 : "%09" PRIu64, remainder);
        if (digits < 0 || (size_t)digits > position) rif_fail("integer formatting failed");
        position -= (size_t)digits;
        memcpy(result + position, block, (size_t)digits);
    }
    if (value.sign < 0) result[--position] = '-';
    size_t used = capacity - position;
    char *final = (char *)rif_alloc(used);
    memcpy(final, result + position, used);
    return final;
}

static rif_bigint rif_i_from_double(double value, bool nearest) {
    if (!isfinite(value)) rif_fail("integer conversion expects a finite float");
    double integral = nearest ? nearbyint(value) : trunc(value);
    if (!isfinite(integral)) rif_fail("float-to-int conversion failed");
    char buffer[400];
    int length = snprintf(buffer, sizeof(buffer), "%.0f", integral);
    if (length < 0 || (size_t)length >= sizeof(buffer)) rif_fail("float-to-int conversion failed");
    return rif_i_parse_decimal(buffer);
}

static rif_bigint rif_i_abs(rif_bigint value) {
    value.sign = value.length == 0 ? 0 : 1;
    return value;
}

static rif_bigint rif_i_min(rif_bigint left, rif_bigint right) {
    return rif_i_cmp(&left, &right) <= 0 ? left : right;
}

static rif_bigint rif_i_max(rif_bigint left, rif_bigint right) {
    return rif_i_cmp(&left, &right) >= 0 ? left : right;
}

static double rif_f_result(double value) {
    if (!isfinite(value)) rif_fail("floating-point result is not finite");
    return value;
}

static double rif_f_div(double left, double right) {
    if (right == 0.0) rif_fail("division by zero");
    return rif_f_result(left / right);
}

static uint64_t rif_i_top_bits(const rif_bigint *value, size_t count) {
    size_t bits = rif_i_bit_length(value);
    size_t shift = bits > count ? bits - count : 0;
    uint64_t result = 0;
    for (size_t offset = count; offset > 0; --offset) {
        size_t bit_index = shift + offset - 1;
        size_t limb_index = bit_index / 32;
        unsigned bit_offset = (unsigned)(bit_index % 32);
        uint64_t bit = limb_index < value->length
            ? ((value->limbs[limb_index] >> bit_offset) & 1U)
            : 0;
        result = (result << 1) | bit;
    }
    return result;
}

static double rif_i_div_to_float(rif_bigint left, rif_bigint right) {
    if (right.sign == 0) rif_fail("division by zero");
    return rif_f_div(rif_i_to_double(left), rif_i_to_double(right));
}

static double rif_sqrt(double value) {
    if (value < 0.0) rif_fail("sqrt expects a non-negative value");
    return rif_f_result(sqrt(value));
}

static bool rif_same_float(double left, double right) {
    uint64_t left_bits = 0, right_bits = 0;
    memcpy(&left_bits, &left, sizeof(left_bits));
    memcpy(&right_bits, &right, sizeof(right_bits));
    return left_bits == right_bits;
}

/* Shortest round-tripping decimal with Python repr's fixed/scientific thresholds. */
static void rif_format_float(double value, char *output, size_t capacity) {
    if (!isfinite(value)) rif_fail("cannot format a non-finite float");
    if (value == 0.0) {
        const char *zero = signbit(value) ? "-0.0" : "0.0";
        if (strlen(zero) + 1 > capacity) rif_fail("float formatting buffer is too small");
        strcpy(output, zero);
        return;
    }

    char candidate[64];
    bool found = false;
    for (int precision = 1; precision <= 17; ++precision) {
        int count = snprintf(candidate, sizeof(candidate), "%.*g", precision, value);
        if (count < 0 || (size_t)count >= sizeof(candidate)) {
            rif_fail("could not format float as string");
        }
        char *end = NULL;
        double parsed = strtod(candidate, &end);
        if (end != candidate && *end == '\0' && rif_same_float(parsed, value)) {
            found = true;
            break;
        }
    }
    if (!found) {
        int count = snprintf(candidate, sizeof(candidate), "%.17g", value);
        if (count < 0 || (size_t)count >= sizeof(candidate)) rif_fail("could not format float as string");
    }

    bool negative = candidate[0] == '-';
    const char *body = candidate + (negative ? 1 : 0);
    const char *exponent_marker = strchr(body, 'e');
    if (exponent_marker == NULL) exponent_marker = strchr(body, 'E');
    int explicit_exponent = exponent_marker == NULL ? 0 : atoi(exponent_marker + 1);
    const char *mantissa_end = exponent_marker == NULL ? body + strlen(body) : exponent_marker;
    char digits[64];
    size_t digit_count = 0;
    size_t digits_before_point = 0;
    bool point_seen = false;
    for (const char *cursor = body; cursor < mantissa_end; ++cursor) {
        if (*cursor == '.') { point_seen = true; continue; }
        if (*cursor >= '0' && *cursor <= '9') {
            if (!point_seen) ++digits_before_point;
            digits[digit_count++] = *cursor;
        }
    }
    size_t leading_zeroes = 0;
    while (leading_zeroes < digit_count && digits[leading_zeroes] == '0') ++leading_zeroes;
    if (leading_zeroes == digit_count) {
        const char *zero = negative ? "-0.0" : "0.0";
        if (strlen(zero) + 1 > capacity) rif_fail("float formatting buffer is too small");
        strcpy(output, zero);
        return;
    }
    int decimal_exponent = (int)digits_before_point + explicit_exponent
        - (int)leading_zeroes - 1;
    size_t first = leading_zeroes;
    while (digit_count > first + 1 && digits[digit_count - 1] == '0') --digit_count;
    size_t significant_count = digit_count - first;
    size_t position = 0;
    if (negative) output[position++] = '-';

    if (decimal_exponent >= -4 && decimal_exponent < 16) {
        int decimal_position = decimal_exponent + 1;
        if (decimal_position <= 0) {
            output[position++] = '0';
            output[position++] = '.';
            for (int index = 0; index < -decimal_position; ++index) output[position++] = '0';
            memcpy(output + position, digits + first, significant_count);
            position += significant_count;
        } else if ((size_t)decimal_position >= significant_count) {
            memcpy(output + position, digits + first, significant_count);
            position += significant_count;
            for (size_t index = significant_count; index < (size_t)decimal_position; ++index) output[position++] = '0';
            output[position++] = '.';
            output[position++] = '0';
        } else {
            memcpy(output + position, digits + first, (size_t)decimal_position);
            position += (size_t)decimal_position;
            output[position++] = '.';
            memcpy(output + position, digits + first + decimal_position, significant_count - (size_t)decimal_position);
            position += significant_count - (size_t)decimal_position;
        }
    } else {
        output[position++] = digits[first];
        if (significant_count > 1) {
            output[position++] = '.';
            memcpy(output + position, digits + first + 1, significant_count - 1);
            position += significant_count - 1;
        }
        output[position++] = 'e';
        output[position++] = decimal_exponent < 0 ? '-' : '+';
        unsigned magnitude = (unsigned)(decimal_exponent < 0 ? -decimal_exponent : decimal_exponent);
        if (magnitude < 10) output[position++] = '0';
        char exponent_buffer[16];
        int exponent_length = snprintf(exponent_buffer, sizeof(exponent_buffer), "%u", magnitude);
        if (exponent_length < 1 || (size_t)exponent_length > sizeof(exponent_buffer)) rif_fail("float exponent formatting failed");
        memcpy(output + position, exponent_buffer, (size_t)exponent_length);
        position += (size_t)exponent_length;
    }
    if (position + 1 > capacity) rif_fail("float formatting buffer is too small");
    output[position] = '\0';
}

static const char *rif_to_string_f64(double value) {
    char buffer[96];
    rif_format_float(value, buffer, sizeof(buffer));
    size_t length = strlen(buffer);
    char *result = (char *)rif_alloc(length + 1);
    memcpy(result, buffer, length + 1);
    return result;
}

typedef struct {
    char *data;
    size_t length;
    size_t capacity;
} rif_string_builder;

static void rif_sb_append_n(rif_string_builder *builder, const char *text, size_t length) {
    if (length > RIF_NATIVE_MAX_STRING_BYTES - builder->length) {
        rif_fail("string length limit (16777216 bytes) exceeded");
    }
    size_t required = builder->length + length + 1;
    if (required > builder->capacity) {
        size_t next = builder->capacity == 0 ? 64 : builder->capacity;
        while (next < required) {
            if (next > RIF_NATIVE_MAX_STRING_BYTES / 2) {
                next = RIF_NATIVE_MAX_STRING_BYTES + 1;
                break;
            }
            next *= 2;
        }
        char *replacement = (char *)rif_alloc(next);
        if (builder->data != NULL) memcpy(replacement, builder->data, builder->length);
        builder->data = replacement;
        builder->capacity = next;
    }
    memcpy(builder->data + builder->length, text, length);
    builder->length += length;
    builder->data[builder->length] = '\0';
}

static void rif_sb_append(rif_string_builder *builder, const char *text) {
    rif_sb_append_n(builder, text, strlen(text));
}

static const char *rif_sb_finish(rif_string_builder *builder) {
    if (builder->data == NULL) {
        char *empty = (char *)rif_alloc(1);
        empty[0] = '\0';
        return empty;
    }
    return builder->data;
}

static const char *rif_str_concat(const char *left, const char *right) {
    size_t left_length = strlen(left);
    size_t right_length = strlen(right);
    if (right_length > SIZE_MAX - left_length - 1) rif_fail("string concatenation length overflow");
    size_t total = left_length + right_length;
    if (total > RIF_NATIVE_MAX_STRING_BYTES) rif_fail("string byte-size limit exceeded");
    char *result = (char *)rif_alloc(total + 1);
    memcpy(result, left, left_length);
    memcpy(result + left_length, right, right_length + 1);
    rif_validate_string(result);
    return result;
}

static bool rif_utf8_valid(const unsigned char *text) {
    size_t index = 0;
    while (text[index] != 0) {
        unsigned char first = text[index++];
        if (first < 0x80) continue;
        unsigned needed;
        uint32_t codepoint;
        if (first >= 0xC2 && first <= 0xDF) { needed = 1; codepoint = first & 0x1F; }
        else if (first >= 0xE0 && first <= 0xEF) { needed = 2; codepoint = first & 0x0F; }
        else if (first >= 0xF0 && first <= 0xF4) { needed = 3; codepoint = first & 0x07; }
        else return false;
        for (unsigned offset = 0; offset < needed; ++offset) {
            unsigned char next = text[index++];
            if (next == 0 || (next & 0xC0) != 0x80) return false;
            codepoint = (codepoint << 6) | (next & 0x3F);
        }
        if ((needed == 1 && codepoint < 0x80) ||
            (needed == 2 && codepoint < 0x800) ||
            (needed == 3 && codepoint < 0x10000) ||
            codepoint > 0x10FFFF || (codepoint >= 0xD800 && codepoint <= 0xDFFF)) return false;
    }
    return true;
}

static size_t rif_utf8_next(const char *text, size_t offset) {
    unsigned char first = (unsigned char)text[offset];
    if (first == 0) return offset;
    size_t width = first < 0x80 ? 1 : (first < 0xE0 ? 2 : (first < 0xF0 ? 3 : 4));
    return offset + width;
}

static size_t rif_utf8_length(const char *text) {
    const unsigned char *bytes = (const unsigned char *)text;
    if (!rif_utf8_valid(bytes)) rif_fail("string contains invalid UTF-8");
    size_t count = 0;
    for (size_t offset = 0; bytes[offset] != 0; ++count) offset = rif_utf8_next(text, offset);
    return count;
}

static void rif_validate_string(const char *text) {
    if (text == NULL) rif_fail("string value is null");
    size_t bytes = strlen(text);
    if (bytes > RIF_NATIVE_MAX_STRING_BYTES) rif_fail("string byte-size limit exceeded");
    if (rif_utf8_length(text) > RIF_NATIVE_MAX_STRING_LENGTH) {
        rif_fail_limit("string length limit", RIF_NATIVE_MAX_STRING_LENGTH);
    }
}

static const char *rif_substring(const char *text, rif_bigint start_value, rif_bigint end_value) {
    size_t start = rif_i_to_size(start_value, "substring indices are outside the string bounds");
    size_t end = rif_i_to_size(end_value, "substring indices are outside the string bounds");
    size_t byte_start = 0;
    size_t byte_end = 0;
    size_t index = 0;
    size_t total_bytes = strlen(text);
    if (!rif_utf8_valid((const unsigned char *)text)) rif_fail("string contains invalid UTF-8");
    while (index < start && byte_start < total_bytes) { byte_start = rif_utf8_next(text, byte_start); ++index; }
    if (index != start) rif_fail("substring indices are outside the string bounds");
    byte_end = byte_start;
    while (index < end && byte_end < total_bytes) { byte_end = rif_utf8_next(text, byte_end); ++index; }
    if (index != end || end < start) rif_fail("substring indices are outside the string bounds");
    size_t length = byte_end - byte_start;
    char *result = (char *)rif_alloc(length + 1);
    memcpy(result, text + byte_start, length);
    result[length] = '\0';
    rif_validate_string(result);
    return result;
}

static bool rif_contains(const char *source, const char *needle) {
    return strstr(source, needle) != NULL;
}
static bool rif_starts_with(const char *source, const char *prefix) {
    return strncmp(source, prefix, strlen(prefix)) == 0;
}
static bool rif_ends_with(const char *source, const char *suffix) {
    size_t a = strlen(source), b = strlen(suffix);
    return b <= a && memcmp(source + a - b, suffix, b) == 0;
}

static rif_value rif_box_int(rif_bigint value) { rif_value result; result.kind = RIF_VALUE_INT; result.as.integer = value; return result; }
static rif_value rif_box_float(double value) { rif_value result; result.kind = RIF_VALUE_FLOAT; result.as.floating = value; return result; }
static rif_value rif_box_bool(bool value) { rif_value result; result.kind = RIF_VALUE_BOOL; result.as.boolean = value; return result; }
static rif_value rif_box_string(const char *value) { rif_value result; result.kind = RIF_VALUE_STRING; result.as.string = value; return result; }
static rif_value rif_box_object(rif_object *value) { rif_value result; result.kind = RIF_VALUE_OBJECT; result.as.object = value; return result; }

static rif_bigint rif_value_int(rif_value value) {
    if (value.kind != RIF_VALUE_INT) rif_fail("expected an integer runtime value");
    return value.as.integer;
}
static double rif_value_float(rif_value value) {
    if (value.kind != RIF_VALUE_FLOAT) rif_fail("expected a float runtime value");
    return value.as.floating;
}
static bool rif_value_bool(rif_value value) {
    if (value.kind != RIF_VALUE_BOOL) rif_fail("expected a boolean runtime value");
    return value.as.boolean;
}
static const char *rif_value_string(rif_value value) {
    if (value.kind != RIF_VALUE_STRING) rif_fail("expected a string runtime value");
    return value.as.string;
}
static rif_object *rif_value_object(rif_value value) {
    if (value.kind != RIF_VALUE_OBJECT || value.as.object == NULL) rif_fail("expected an initialized reference value");
    return value.as.object;
}

static bool rif_type_is_array(const char *type_name) {
    size_t length = strlen(type_name);
    return length >= 2 && type_name[length - 2] == '[' && type_name[length - 1] == ']';
}

static size_t rif_function_type_base_length(const char *type_name) {
    if (type_name == NULL || strncmp(type_name, "fn(", 3) != 0) {
        return type_name == NULL ? 0 : strlen(type_name);
    }
    int depth = 0;
    size_t close = SIZE_MAX;
    for (size_t index = 2; type_name[index] != '\0'; ++index) {
        if (type_name[index] == '(') ++depth;
        else if (type_name[index] == ')') {
            --depth;
            if (depth == 0) { close = index; break; }
        }
    }
    if (close == SIZE_MAX || strncmp(type_name + close + 1, "->", 2) != 0) {
        return strlen(type_name);
    }
    const char *result = type_name + close + 3;
    /* A nested function-valued result owns any row after its own result. */
    if (strncmp(result, "fn(", 3) == 0) return strlen(type_name);
    const char *row = strstr(result, "!{");
    size_t length = strlen(type_name);
    if (row != NULL && length != 0 && type_name[length - 1] == '}') {
        return (size_t)(row - type_name);
    }
    return length;
}

static bool rif_function_type_matches(const char *actual, const char *expected) {
    if (actual == NULL || expected == NULL) return false;
    size_t actual_length = rif_function_type_base_length(actual);
    size_t expected_length = rif_function_type_base_length(expected);
    return actual_length == expected_length &&
        strncmp(actual, expected, actual_length) == 0;
}

static bool rif_value_matches(rif_value value, const char *expected) {
    if (strcmp(expected, "int") == 0) return value.kind == RIF_VALUE_INT;
    if (strcmp(expected, "float") == 0) return value.kind == RIF_VALUE_FLOAT;
    if (strcmp(expected, "bool") == 0) return value.kind == RIF_VALUE_BOOL;
    if (strcmp(expected, "string") == 0) return value.kind == RIF_VALUE_STRING;
    if (strncmp(expected, "fn(", 3) == 0) {
        return value.kind == RIF_VALUE_OBJECT && value.as.object != NULL &&
            value.as.object->kind == RIF_OBJECT_CLOSURE &&
            rif_function_type_matches(value.as.object->type_name, expected);
    }
    if (value.kind != RIF_VALUE_OBJECT || value.as.object == NULL) return false;
    rif_object *object = value.as.object;
    if (rif_type_is_array(expected)) {
        size_t length = strlen(expected);
        size_t element_length = length - 2;
        return object->kind == RIF_OBJECT_ARRAY &&
            strlen(object->as.array.element_type) == element_length &&
            strncmp(object->as.array.element_type, expected, element_length) == 0;
    }
    return strcmp(object->type_name, expected) == 0;
}

static rif_object *rif_object_new(rif_object_kind kind, const char *type_name) {
    rif_object *object = (rif_object *)rif_alloc(sizeof(rif_object));
    object->kind = kind;
    object->type_name = type_name;
    if (rif_allocation_count == 0 || rif_allocations[rif_allocation_count - 1].memory != object) {
        rif_fail("native object allocation registry is inconsistent");
    }
    rif_allocations[rif_allocation_count - 1].is_object = true;
    return object;
}

static rif_object *rif_array_new(const char *element_type, size_t count) {
    if (count > RIF_NATIVE_MAX_ARRAY_ITEMS) rif_fail_limit("array item limit", RIF_NATIVE_MAX_ARRAY_ITEMS);
    rif_object *object = rif_object_new(RIF_OBJECT_ARRAY, NULL);
    object->as.array.element_type = element_type;
    object->as.array.length = count;
    object->as.array.capacity = count;
    object->as.array.items = count == 0 ? NULL : (rif_value *)rif_alloc(count * sizeof(rif_value));
    return object;
}

static void rif_array_set_initial(rif_object *object, size_t index, rif_value value) {
    if (object == NULL || object->kind != RIF_OBJECT_ARRAY || index >= object->as.array.length)
        rif_fail("invalid array construction state");
    if (!rif_value_matches(value, object->as.array.element_type))
        rif_fail("array construction received an element with the wrong runtime type");
    object->as.array.items[index] = value;
}

static size_t rif_array_length(rif_object *object) {
    if (object == NULL || object->kind != RIF_OBJECT_ARRAY) rif_fail("len expects an array");
    return object->as.array.length;
}

static rif_value rif_array_get(rif_object *object, size_t index) {
    if (object == NULL || object->kind != RIF_OBJECT_ARRAY) rif_fail("indexing requires an array");
    if (index >= object->as.array.length) rif_fail("array index out of bounds");
    return object->as.array.items[index];
}

static void rif_array_set(rif_object *object, size_t index, rif_value value) {
    if (object == NULL || object->kind != RIF_OBJECT_ARRAY) rif_fail("index assignment requires an array");
    if (index >= object->as.array.length) rif_fail("array index out of bounds");
    if (!rif_value_matches(value, object->as.array.element_type))
        rif_fail("array element has the wrong runtime type");
    object->as.array.items[index] = value;
}

static void rif_array_push(rif_object *object, rif_value value) {
    if (object == NULL || object->kind != RIF_OBJECT_ARRAY) rif_fail("push expects an array");
    rif_array_data *array = &object->as.array;
    if (!rif_value_matches(value, array->element_type)) rif_fail("push element has the wrong runtime type");
    if (array->length >= RIF_NATIVE_MAX_ARRAY_ITEMS) rif_fail_limit("array item limit", RIF_NATIVE_MAX_ARRAY_ITEMS);
    if (array->length == array->capacity) {
        size_t next = array->capacity == 0 ? 4 : array->capacity * 2;
        if (next < array->capacity || next > RIF_NATIVE_MAX_ARRAY_ITEMS) next = RIF_NATIVE_MAX_ARRAY_ITEMS;
        rif_value *items = (rif_value *)rif_alloc(next * sizeof(rif_value));
        if (array->length != 0) memcpy(items, array->items, array->length * sizeof(rif_value));
        array->items = items;
        array->capacity = next;
    }
    array->items[array->length++] = value;
}

static rif_value rif_array_pop(rif_object *object) {
    if (object == NULL || object->kind != RIF_OBJECT_ARRAY) rif_fail("pop expects an array");
    rif_array_data *array = &object->as.array;
    if (array->length == 0) rif_fail("pop from empty array");
    return array->items[--array->length];
}

static rif_object *rif_struct_new(
    const char *type_name, size_t count,
    const char *const *names, const char *const *types
) {
    rif_object *object = rif_object_new(RIF_OBJECT_STRUCT, type_name);
    object->as.record.count = count;
    object->as.record.names = count == 0 ? NULL : (const char **)rif_alloc(count * sizeof(const char *));
    object->as.record.types = count == 0 ? NULL : (const char **)rif_alloc(count * sizeof(const char *));
    if (count != 0) {
        memcpy((void *)object->as.record.names, names, count * sizeof(const char *));
        memcpy((void *)object->as.record.types, types, count * sizeof(const char *));
    }
    object->as.record.values = count == 0 ? NULL : (rif_value *)rif_alloc(count * sizeof(rif_value));
    object->as.record.initialized = count == 0 ? NULL : (bool *)rif_alloc(count * sizeof(bool));
    return object;
}

static size_t rif_struct_field_index(rif_object *object, const char *field) {
    if (object == NULL || object->kind != RIF_OBJECT_STRUCT) rif_fail("field access requires a struct");
    for (size_t index = 0; index < object->as.record.count; ++index) {
        if (strcmp(object->as.record.names[index], field) == 0) return index;
    }
    rif_fail("unknown struct field");
    return 0;
}

static rif_value rif_struct_get(rif_object *object, const char *field) {
    size_t index = rif_struct_field_index(object, field);
    if (!object->as.record.initialized[index]) rif_fail("struct field read before initialization");
    return object->as.record.values[index];
}

static void rif_struct_set(rif_object *object, const char *field, rif_value value) {
    size_t index = rif_struct_field_index(object, field);
    if (!rif_value_matches(value, object->as.record.types[index])) rif_fail("struct field has the wrong runtime type");
    object->as.record.values[index] = value;
    object->as.record.initialized[index] = true;
}

static rif_object *rif_closure_new(
    const char *signature,
    rif_closure_entry entry,
    size_t arity,
    size_t capture_count,
    const rif_value *captures
) {
    if (signature == NULL || entry == NULL) rif_fail("invalid closure construction metadata");
    rif_object *object = rif_object_new(RIF_OBJECT_CLOSURE, signature);
    object->as.closure.entry = entry;
    object->as.closure.arity = arity;
    object->as.closure.capture_count = capture_count;
    object->as.closure.captures = capture_count == 0 ? NULL :
        (rif_value *)rif_alloc(capture_count * sizeof(rif_value));
    if (capture_count != 0) {
        if (captures == NULL) rif_fail("closure captures are missing");
        memcpy(object->as.closure.captures, captures, capture_count * sizeof(rif_value));
    }
    return object;
}

static rif_value rif_closure_call(
    rif_object *object,
    const char *signature,
    size_t argument_count,
    const rif_value *arguments
) {
    if (object == NULL || object->kind != RIF_OBJECT_CLOSURE) rif_fail("indirect call requires a closure");
    if (!rif_function_type_matches(object->type_name, signature)) rif_fail("indirect closure signature mismatch");
    if (argument_count != object->as.closure.arity) rif_fail("indirect call argument count mismatch");
    return object->as.closure.entry(
        argument_count, arguments,
        object->as.closure.capture_count,
        object->as.closure.captures
    );
}

static rif_object *rif_enum_new(
    const char *type_name, const char *variant, size_t count,
    const char *const *types, const rif_value *values
) {
    rif_object *object = rif_object_new(RIF_OBJECT_ENUM, type_name);
    object->as.enumeration.variant = variant;
    object->as.enumeration.count = count;
    object->as.enumeration.types = count == 0 ? NULL : (const char **)rif_alloc(count * sizeof(const char *));
    if (count != 0) memcpy((void *)object->as.enumeration.types, types, count * sizeof(const char *));
    object->as.enumeration.values = count == 0 ? NULL : (rif_value *)rif_alloc(count * sizeof(rif_value));
    for (size_t index = 0; index < count; ++index) {
        if (!rif_value_matches(values[index], types[index])) rif_fail("enum payload has the wrong runtime type");
        object->as.enumeration.values[index] = values[index];
    }
    return object;
}

static bool rif_enum_is(rif_object *object, const char *type_name, const char *variant) {
    return object != NULL && object->kind == RIF_OBJECT_ENUM &&
        strcmp(object->type_name, type_name) == 0 &&
        strcmp(object->as.enumeration.variant, variant) == 0;
}

static rif_value rif_enum_get(rif_object *object, const char *type_name, const char *variant, size_t index) {
    if (!rif_enum_is(object, type_name, variant)) rif_fail("enum payload access used the wrong variant");
    if (index >= object->as.enumeration.count) rif_fail("enum payload index out of bounds");
    return object->as.enumeration.values[index];
}

static bool rif_value_equal(rif_value left, rif_value right, size_t depth) {
    if (depth > 128) rif_fail("enum equality nesting limit exceeded");
    if (left.kind != right.kind) return false;
    switch (left.kind) {
        case RIF_VALUE_INT: return rif_i_cmp(&left.as.integer, &right.as.integer) == 0;
        case RIF_VALUE_FLOAT: return left.as.floating == right.as.floating;
        case RIF_VALUE_BOOL: return left.as.boolean == right.as.boolean;
        case RIF_VALUE_STRING: return strcmp(left.as.string, right.as.string) == 0;
        case RIF_VALUE_OBJECT: {
            rif_object *a = left.as.object, *b = right.as.object;
            if (a == NULL || b == NULL || a->kind != b->kind) return a == b;
            if (a->kind == RIF_OBJECT_ARRAY) {
                if (strcmp(a->as.array.element_type, b->as.array.element_type) != 0 ||
                    a->as.array.length != b->as.array.length) return false;
                for (size_t index = 0; index < a->as.array.length; ++index) {
                    if (!rif_value_equal(a->as.array.items[index], b->as.array.items[index], depth + 1)) return false;
                }
                return true;
            }
            if (a->kind == RIF_OBJECT_STRUCT) {
                if (strcmp(a->type_name, b->type_name) != 0 ||
                    a->as.record.count != b->as.record.count) return false;
                for (size_t index = 0; index < a->as.record.count; ++index) {
                    if (strcmp(a->as.record.names[index], b->as.record.names[index]) != 0 ||
                        strcmp(a->as.record.types[index], b->as.record.types[index]) != 0 ||
                        a->as.record.initialized[index] != b->as.record.initialized[index]) return false;
                    if (a->as.record.initialized[index] &&
                        !rif_value_equal(a->as.record.values[index], b->as.record.values[index], depth + 1)) return false;
                }
                return true;
            }
            if (a->kind == RIF_OBJECT_CLOSURE) return a == b;
            if (strcmp(a->type_name, b->type_name) != 0 ||
                strcmp(a->as.enumeration.variant, b->as.enumeration.variant) != 0 ||
                a->as.enumeration.count != b->as.enumeration.count) return false;
            for (size_t index = 0; index < a->as.enumeration.count; ++index) {
                if (!rif_value_equal(a->as.enumeration.values[index], b->as.enumeration.values[index], depth + 1)) return false;
            }
            return true;
        }
    }
    return false;
}

static void rif_format_value(rif_string_builder *builder, rif_value value, size_t depth) {
    if (depth > 64) { rif_sb_append(builder, "..."); return; }
    char buffer[64];
    switch (value.kind) {
        case RIF_VALUE_INT:
            rif_sb_append(builder, rif_i_to_string(value.as.integer));
            return;
        case RIF_VALUE_FLOAT:
            rif_sb_append(builder, rif_to_string_f64(value.as.floating));
            return;
        case RIF_VALUE_BOOL:
            rif_sb_append(builder, value.as.boolean ? "true" : "false");
            return;
        case RIF_VALUE_STRING:
            rif_sb_append(builder, value.as.string);
            return;
        case RIF_VALUE_OBJECT: {
            rif_object *object = value.as.object;
            if (object == NULL) { rif_sb_append(builder, "<null>"); return; }
            if (object->kind == RIF_OBJECT_ARRAY) {
                rif_sb_append(builder, "[");
                for (size_t index = 0; index < object->as.array.length; ++index) {
                    if (index != 0) rif_sb_append(builder, ", ");
                    rif_format_value(builder, object->as.array.items[index], depth + 1);
                }
                rif_sb_append(builder, "]");
            } else if (object->kind == RIF_OBJECT_STRUCT) {
                rif_sb_append(builder, object->type_name);
                rif_sb_append(builder, "{");
                for (size_t index = 0; index < object->as.record.count; ++index) {
                    if (index != 0) rif_sb_append(builder, ", ");
                    rif_sb_append(builder, object->as.record.names[index]);
                    rif_sb_append(builder, ": ");
                    if (object->as.record.initialized[index]) {
                        rif_format_value(builder, object->as.record.values[index], depth + 1);
                    } else {
                        rif_sb_append(builder, "<uninitialized>");
                    }
                }
                rif_sb_append(builder, "}");
            } else if (object->kind == RIF_OBJECT_CLOSURE) {
                rif_sb_append(builder, "<closure ");
                rif_sb_append(builder, object->type_name);
                rif_sb_append(builder, ">");
            } else if (object->kind == RIF_OBJECT_TASK) {
                rif_sb_append(builder, "<task>");
            } else if (object->kind == RIF_OBJECT_ACTOR) {
                rif_sb_append(builder, "<actor ");
                rif_sb_append(builder, object->type_name);
                rif_sb_append(builder, ">");
            } else {
                rif_sb_append(builder, object->type_name);
                rif_sb_append(builder, ".");
                rif_sb_append(builder, object->as.enumeration.variant);
                if (object->as.enumeration.count != 0) {
                    rif_sb_append(builder, "(");
                    for (size_t index = 0; index < object->as.enumeration.count; ++index) {
                        if (index != 0) rif_sb_append(builder, ", ");
                        rif_format_value(builder, object->as.enumeration.values[index], depth + 1);
                    }
                    rif_sb_append(builder, ")");
                }
            }
            return;
        }
    }
    (void)snprintf(buffer, sizeof(buffer), "?");
}

static void rif_require_capability(bool granted, const char *effect) {
    if (!granted) {
        char message[160];
        (void)snprintf(message, sizeof(message), "Capability '%s' is not granted to this execution", effect);
        rif_fail(message);
    }
}

static const char *rif_value_to_string(rif_value value) {
    rif_string_builder builder = {NULL, 0, 0};
    rif_format_value(&builder, value, 0);
    const char *rendered = rif_sb_finish(&builder);
    rif_validate_string(rendered);
    return rendered;
}

static void rif_print_value(rif_value value) {
    rif_require_capability(RIF_NATIVE_ALLOW_CONSOLE_WRITE != 0, "ConsoleWrite");
    const char *rendered = rif_value_to_string(value);
    size_t character_count = rif_utf8_length(rendered);
    if (character_count > RIF_NATIVE_MAX_OUTPUT_CHARS - rif_output_chars) {
        rif_fail("captured output limit exceeded");
    }
    rif_output_chars += character_count;
    size_t byte_count = strlen(rendered);
    if (byte_count != 0 && fwrite(rendered, 1, byte_count, stdout) != byte_count) {
        rif_fail("could not write program output");
    }
    if (fputc('\n', stdout) == EOF) rif_fail("could not write program output");
}

#if RIF_NATIVE_ALLOW_FILE_IO

static char *rif_path_join(const char *left, const char *right) {
    size_t a = strlen(left), b = strlen(right);
    if (a + b + 2 > PATH_MAX) rif_fail("file path is too long");
    char *result = (char *)rif_alloc(a + b + 2);
    memcpy(result, left, a);
#if defined(_WIN32)
    if (a > 0 && left[a - 1] != '\\' && left[a - 1] != '/') result[a++] = '\\';
#else
    if (a > 0 && left[a - 1] != '/') result[a++] = '/';
#endif
    memcpy(result + a, right, b + 1);
    return result;
}

static void rif_validate_relative_path(const char *path) {
    if (path == NULL || path[0] == '\0' || path[0] == '/' ||
        strchr(path, '\\') != NULL || strchr(path, ':') != NULL) {
        rif_fail("file path must be a non-empty relative path using '/' separators");
    }
    const char *segment = path;
    for (const char *cursor = path;; ++cursor) {
        if (*cursor == '/' || *cursor == '\0') {
            size_t length = (size_t)(cursor - segment);
            if (length == 0 || (length == 1 && segment[0] == '.') ||
                (length == 2 && segment[0] == '.' && segment[1] == '.')) {
                rif_fail("file path contains an invalid or escaping path segment");
            }
            segment = cursor + 1;
            if (*cursor == '\0') break;
        }
    }
}

static bool rif_path_inside_root(const char *root, const char *resolved) {
    size_t length = strlen(root);
#if defined(_WIN32)
    if (length == 3 && root[1] == ':' && (root[2] == '\\' || root[2] == '/')) {
        return _strnicmp(root, resolved, 3) == 0;
    }
    while (length > 3 && (root[length - 1] == '\\' || root[length - 1] == '/')) --length;
    if (_strnicmp(root, resolved, length) != 0) return false;
    return resolved[length] == '\0' || resolved[length] == '\\' || resolved[length] == '/';
#else
    if (length == 1 && root[0] == '/') return resolved[0] == '/';
    if (strncmp(root, resolved, length) != 0) return false;
    return resolved[length] == '\0' || resolved[length] == '/';
#endif
}

#if defined(_WIN32)
static bool rif_windows_final_path(const char *path, char output[PATH_MAX]) {
    HANDLE handle = CreateFileA(
        path,
        FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        NULL,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS,
        NULL
    );
    if (handle == INVALID_HANDLE_VALUE) return false;
    char raw[PATH_MAX];
    DWORD length = GetFinalPathNameByHandleA(
        handle, raw, (DWORD)sizeof(raw), FILE_NAME_NORMALIZED | VOLUME_NAME_DOS
    );
    bool path_failed = length == 0 || length >= sizeof(raw);
    DWORD path_error = path_failed ? GetLastError() : ERROR_SUCCESS;
    CloseHandle(handle);
    if (path_failed) {
        SetLastError(path_error == ERROR_SUCCESS ? ERROR_INSUFFICIENT_BUFFER : path_error);
        return false;
    }
    const char *normalized = raw;
    if (strncmp(raw, "\\\\?\\UNC\\", 8) == 0) {
        int written = snprintf(output, PATH_MAX, "\\\\%s", raw + 8);
        return written > 0 && written < PATH_MAX;
    }
    if (strncmp(raw, "\\\\?\\", 4) == 0) normalized = raw + 4;
    size_t size = strlen(normalized);
    if (size + 1 > PATH_MAX) return false;
    memcpy(output, normalized, size + 1);
    return true;
}
#endif

static void rif_resolve_root_for(
    const char *configured_root,
    char root[PATH_MAX]
) {
#if defined(_WIN32)
    if (!rif_windows_final_path(configured_root, root)) {
        rif_fail("configured file root is unavailable");
    }
#else
    if (realpath(configured_root, root) == NULL) {
        rif_fail("configured file root is unavailable");
    }
#endif
}

static void rif_resolve_root(char root[PATH_MAX]) {
    rif_resolve_root_for(RIF_NATIVE_FILE_READ_ROOT, root);
}

static char *rif_resolve_existing(const char *relative, bool missing_ok) {
    rif_validate_relative_path(relative);
    char root[PATH_MAX];
    rif_resolve_root(root);
    char *candidate = rif_path_join(root, relative);
    char resolved[PATH_MAX];
#if defined(_WIN32)
    if (!rif_windows_final_path(candidate, resolved)) {
        DWORD error = GetLastError();
        if (missing_ok && (error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND)) return NULL;
        rif_fail("file does not exist or cannot be resolved");
    }
#else
    if (realpath(candidate, resolved) == NULL) {
        if (missing_ok && (errno == ENOENT || errno == ENOTDIR)) return NULL;
        rif_fail("file does not exist or cannot be resolved");
    }
#endif
    if (!rif_path_inside_root(root, resolved)) {
        rif_fail("file path escapes the configured file root");
    }
    char *result = (char *)rif_alloc(strlen(resolved) + 1);
    strcpy(result, resolved);
    return result;
}

static bool rif_file_exists(const char *relative) {
    rif_require_capability(RIF_NATIVE_ALLOW_FILE_READ != 0, "FileRead");
    char *path = rif_resolve_existing(relative, true);
    if (path == NULL) return false;
#if defined(_WIN32)
    DWORD attributes = GetFileAttributesA(path);
    if (attributes == INVALID_FILE_ATTRIBUTES) {
        DWORD error = GetLastError();
        if (error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND) return false;
        rif_fail("could not inspect file");
    }
    return (attributes & FILE_ATTRIBUTE_DIRECTORY) == 0;
#else
    struct stat status;
    if (stat(path, &status) != 0) {
        if (errno == ENOENT || errno == ENOTDIR) return false;
        rif_fail("could not inspect file");
    }
    return S_ISREG(status.st_mode);
#endif
}

static const char *rif_read_text(const char *relative) {
    rif_require_capability(RIF_NATIVE_ALLOW_FILE_READ != 0, "FileRead");
    char *path = rif_resolve_existing(relative, false);
#if defined(_WIN32)
    HANDLE handle = CreateFileA(
        path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL, NULL
    );
    if (handle == INVALID_HANDLE_VALUE) rif_fail("could not open file for reading");
    LARGE_INTEGER size;
    if (!GetFileSizeEx(handle, &size) || size.QuadPart < 0 ||
        (uint64_t)size.QuadPart > (uint64_t)RIF_NATIVE_MAX_FILE_BYTES) {
        CloseHandle(handle);
        rif_fail("file exceeds the configured read limit");
    }
    size_t length = (size_t)size.QuadPart;
    char *content = (char *)rif_alloc(length + 1);
    size_t offset = 0;
    while (offset < length) {
        DWORD chunk = (DWORD)((length - offset) > UINT32_MAX ? UINT32_MAX : (length - offset));
        DWORD read_count = 0;
        if (!ReadFile(handle, content + offset, chunk, &read_count, NULL) || read_count == 0) {
            CloseHandle(handle);
            rif_fail("could not read file");
        }
        offset += read_count;
    }
    CloseHandle(handle);
#else
    FILE *handle = fopen(path, "rb");
    if (handle == NULL) rif_fail("could not open file for reading");
    if (fseek(handle, 0, SEEK_END) != 0) { fclose(handle); rif_fail("could not seek input file"); }
    long file_length = ftell(handle);
    if (file_length < 0 || (unsigned long)file_length > RIF_NATIVE_MAX_FILE_BYTES) {
        fclose(handle); rif_fail("file exceeds the configured read limit");
    }
    if (fseek(handle, 0, SEEK_SET) != 0) { fclose(handle); rif_fail("could not rewind input file"); }
    size_t length = (size_t)file_length;
    char *content = (char *)rif_alloc(length + 1);
    size_t read_count = fread(content, 1, length, handle);
    if (ferror(handle) || read_count != length) { fclose(handle); rif_fail("could not read file"); }
    fclose(handle);
#endif
    if (memchr(content, '\0', length) != NULL) {
        rif_fail("native strings do not support NUL bytes in file content");
    }
    content[length] = '\0';
    rif_validate_string(content);
    return content;
}

static bool rif_write_text(const char *relative, const char *content) {
    rif_require_capability(RIF_NATIVE_ALLOW_FILE_WRITE != 0, "FileWrite");
    rif_validate_relative_path(relative);
    size_t length = strlen(content);
    if (length > RIF_NATIVE_MAX_FILE_BYTES) rif_fail("file exceeds the configured write limit");
    char *copy = (char *)rif_alloc(strlen(relative) + 1);
    strcpy(copy, relative);
    char *slash = strrchr(copy, '/');
    const char *filename = copy;
    char parent_relative[PATH_MAX];
    if (slash != NULL) {
        *slash = '\0';
        filename = slash + 1;
        if (strlen(copy) + 1 > sizeof(parent_relative)) rif_fail("file path is too long");
        strcpy(parent_relative, copy);
    } else {
        parent_relative[0] = '\0';
    }
    if (*filename == '\0') rif_fail("file path has no filename");

    char root[PATH_MAX], parent[PATH_MAX];
    rif_resolve_root_for(RIF_NATIVE_FILE_WRITE_ROOT, root);
    if (parent_relative[0] == '\0') {
        strcpy(parent, root);
    } else {
        char *parent_candidate = rif_path_join(root, parent_relative);
#if defined(_WIN32)
        if (!rif_windows_final_path(parent_candidate, parent)) {
            rif_fail("file parent directory does not exist");
        }
        DWORD parent_attributes = GetFileAttributesA(parent);
        if (parent_attributes == INVALID_FILE_ATTRIBUTES ||
            (parent_attributes & FILE_ATTRIBUTE_DIRECTORY) == 0) {
            rif_fail("file parent path is not a directory");
        }
#else
        if (realpath(parent_candidate, parent) == NULL) {
            rif_fail("file parent directory does not exist");
        }
        struct stat parent_status;
        if (stat(parent, &parent_status) != 0 || !S_ISDIR(parent_status.st_mode)) {
            rif_fail("file parent path is not a directory");
        }
#endif
    }
    if (!rif_path_inside_root(root, parent)) {
        rif_fail("file path escapes the configured file root");
    }
    char *target = rif_path_join(parent, filename);
    static unsigned long sequence = 0;
    char temporary[PATH_MAX];

#if defined(_WIN32)
    HANDLE handle = INVALID_HANDLE_VALUE;
    for (unsigned attempt = 0; attempt < 32; ++attempt) {
        unsigned long token = ++sequence;
        int written = snprintf(
            temporary, sizeof(temporary), "%s\\.rifai-native-%lu-%u.tmp",
            parent, token, attempt
        );
        if (written < 0 || (size_t)written >= sizeof(temporary)) {
            rif_fail("temporary file path is too long");
        }
        handle = CreateFileA(
            temporary, GENERIC_WRITE, 0, NULL, CREATE_NEW,
            FILE_ATTRIBUTE_TEMPORARY, NULL
        );
        if (handle != INVALID_HANDLE_VALUE) break;
        DWORD error = GetLastError();
        if (error != ERROR_FILE_EXISTS && error != ERROR_ALREADY_EXISTS) {
            rif_fail("could not create temporary output file");
        }
    }
    if (handle == INVALID_HANDLE_VALUE) rif_fail("could not reserve a temporary output file");
    size_t offset = 0;
    while (offset < length) {
        DWORD chunk = (DWORD)((length - offset) > UINT32_MAX ? UINT32_MAX : (length - offset));
        DWORD written = 0;
        if (!WriteFile(handle, content + offset, chunk, &written, NULL) || written == 0) {
            CloseHandle(handle);
            DeleteFileA(temporary);
            rif_fail("could not write output file");
        }
        offset += written;
    }
    bool ok = FlushFileBuffers(handle) != 0;
    if (!CloseHandle(handle)) ok = false;
    if (!ok) {
        DeleteFileA(temporary);
        rif_fail("could not flush output file");
    }
    if (!MoveFileExA(
        temporary, target, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH
    )) {
        DeleteFileA(temporary);
        rif_fail("could not atomically replace output file");
    }
#else
    FILE *handle = NULL;
    for (unsigned attempt = 0; attempt < 32; ++attempt) {
        unsigned long token = ++sequence;
        int written = snprintf(
            temporary, sizeof(temporary), "%s/.rifai-native-%lu-%u.tmp",
            parent, token, attempt
        );
        if (written < 0 || (size_t)written >= sizeof(temporary)) rif_fail("temporary file path is too long");
        handle = fopen(temporary, "wbx");
        if (handle != NULL) break;
        if (errno != EEXIST) rif_fail("could not create temporary output file");
    }
    if (handle == NULL) rif_fail("could not reserve a temporary output file");
    size_t written = fwrite(content, 1, length, handle);
    bool ok = written == length && fflush(handle) == 0;
    if (ok) ok = fsync(fileno(handle)) == 0;
    if (fclose(handle) != 0) ok = false;
    if (!ok) { remove(temporary); rif_fail("could not write output file"); }
    if (rename(temporary, target) != 0) { remove(temporary); rif_fail("could not atomically replace output file"); }
#endif
    return true;
}

#endif

