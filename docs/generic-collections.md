# Advanced Generic Collections

Phase 51 extends the bundled @std/collections module while retaining the
original Phase 39 functions and signatures. All APIs are ordinary Rifa'i
source functions and generic nominal types. They pass through the same import
resolver, generic specializer, semantic analyzer, IR, bytecode verifier, VM,
and Native C11 compiler as application code.

## Import and compatibility

    import "@std/collections" as collections;
    import "@std/option";

The collections module imports Option internally for safe lookup and
removal results. Importing @std/option in the application exposes the usual
unwrap_or, is_some, and related helpers. Existing functions such as map,
filter, fold, reverse, concat, unique_int, and sort_int remain available.

## Generic lookup and editing

| API | Behavior |
|---|---|
| get(values, index) | Option<T>; safe indexed lookup |
| first(values) / last(values) | Option<T>; safe endpoint access |
| find(values, predicate) | First matching value as Option<T> |
| find_index(values, predicate) | First matching index, or -1 |
| contains(values, target) / index_of(values, target) | Equality-based search; requires T: Equatable |
| unique(values) | Stable, first-occurrence de-duplication |
| insert_at(values, index, value) | Inserts in place; false for an invalid insertion point |
| remove_at(values, index) | Removes in place and returns Option<T> |
| copy(values) | Shallow copy of the outer array |

Insertion indexes are valid from zero through the current length. Removal
indexes must refer to an existing element. Negative and out-of-range
reads/removals do not trap; they return Option.None.

## Transformations and ordering

- take(values, count) and drop(values, count) clamp negative counts to zero
  and counts above the length to the length.
- slice(values, start, end) returns the bounded half-open range [start, end).
  It clamps both ends and returns an empty array when normalized start is not
  below normalized end.
- take_while and drop_while split at the first predicate failure.
- flat_map(values, transform) maps each input to an array and concatenates
  returned arrays in encounter order.
- partition(values, predicate) returns a two-element T[][]: matching values
  at index 0 and non-matching values at index 1.
- zip(left, right) produces Pair<T, U>[] up to the shorter input. zip_with
  combines corresponding values directly.
- enumerate(values) produces Indexed<T>[] with zero-based positions.
- chunk(values, size) produces non-overlapping chunks; the final chunk may be
  shorter. windows(values, size) produces overlapping windows of the exact
  requested width. Non-positive widths return an empty outer array.
- sort(values), min_value(values), and max_value(values) require T: Ordered
  (currently int and float). Sorting is stable insertion sort and does not
  mutate the input. Empty min/max inputs return Option.None.

## Generic containers

All containers keep their elements in typed arrays and are passed by value
with shared array backing storage, matching existing Rifa'i array semantics.
Mutation functions therefore update the container's backing collection.

### Stack

stack_new<T>(initial: T[]), stack_push, stack_pop, stack_peek, stack_len,
stack_is_empty, and stack_to_array.

The constructor copies its typed initial array. The stack is last-in, first-out. stack_pop and stack_peek return Option<T>,
including None for an empty stack.

### Queue

queue_new<T>(initial: T[]), queue_enqueue, queue_dequeue, queue_peek, queue_len,
queue_is_empty, and queue_to_array.

The constructor copies its typed initial array. The queue is first-in, first-out. Empty dequeue/peek operations return
Option.None. Dequeue currently shifts the backing array, so it is O(n);
this keeps live queue storage compact without tombstones or a separate
capacity/compaction mechanism.

### Set

set_new<T>(initial: T[]), set_add, set_contains, set_remove, set_len, set_is_empty,
and set_to_array.

The constructor copies its initial array and removes duplicates while preserving first occurrences. Sets require T: Equatable + Display and preserve
first-insertion order. set_add returns true only when a new element is
inserted; set_remove returns true only when an element existed.

### Map

map_new<K, V>(initial_keys: K[], initial_values: V[]), map_set, map_get, map_contains_key, map_remove, map_len,
map_is_empty, map_keys, and map_values.

The constructor accepts parallel initial key/value arrays, pairs only up to the shorter length, and keeps the first key position while the last duplicate value wins. Keys require K: Equatable + Display; values require V: Display. The map
preserves key insertion order. Updating an existing key replaces its value
without moving the key. map_set returns true for a new key and false for an
update. Missing lookups return Option.None.

## Example

    import "@std/collections" as collections;
    import "@std/option";

    let stack = collections::stack_new<int>([]);
    collections::stack_push(stack, 10);
    collections::stack_push(stack, 20);
    print(unwrap_or<int>(collections::stack_pop(stack), -1));

    let scores = collections::map_new<string, int>([], []);
    collections::map_set(scores, "compiler", 42);
    print(unwrap_or<int>(collections::map_get(scores, "compiler"), 0));

See examples/phase51_generic_collections.rif for the comprehensive
acceptance example.

## Complexity and limitations

The current Set and Map implementations use linear equality scans;
lookup, insertion, and removal are O(n), not hash-based. Queue dequeue is
O(n) because it shifts the backing array. These choices preserve the current
generic `Equatable + Display` contracts and public container layouts; no
Hashable trait or new runtime collection object is implied.

`sort<T: Ordered>` uses stable bottom-up merge sort: O(n log n) comparisons
and O(n) auxiliary storage. Equal values are taken from the left run first,
preserving input order. The public signature and supported Ordered domain are
unchanged.

The operations are shallow: copying arrays or returning container snapshots
copies the outer array but does not deep-clone nested arrays or nominal values.


## Phase 53 measurement

Run `python benchmarks/phase53_collections.py --sizes 64,256,512 --repeat 3`
to capture VM execution measurements for sort, Set lookup/build, Map
lookup/build, and Queue drain. The JSON report stores raw samples and medians,
alongside the Python/runtime environment. Results are informational: CI does
not apply machine-specific timing thresholds.
