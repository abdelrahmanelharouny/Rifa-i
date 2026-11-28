#define _XOPEN_SOURCE 700
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <inttypes.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifndef RIF_NATIVE_ALLOW_FILE_IO
#define RIF_NATIVE_ALLOW_FILE_IO 0
#endif
#if RIF_NATIVE_ALLOW_FILE_IO
#include <errno.h>
#include <sys/stat.h>
#include <unistd.h>
#ifndef PATH_MAX
#define PATH_MAX 4096
#endif
#endif
#ifndef RIF_NATIVE_FILE_ROOT
#define RIF_NATIVE_FILE_ROOT "."
#endif
#ifndef RIF_NATIVE_MAX_FILE_BYTES
#define RIF_NATIVE_MAX_FILE_BYTES ((size_t)1048576)
#endif

#define RIF_NATIVE_MAX_ALLOC_BYTES ((size_t)268435456)
#define RIF_NATIVE_MAX_STRING_BYTES ((size_t)16777216)
#define RIF_NATIVE_MAX_INTEGER_BITS ((size_t)1000000)
#define RIF_NATIVE_MAX_ARRAY_ITEMS ((size_t)1000000)
#define RIF_NATIVE_BIG_BASE UINT64_C(4294967296)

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

typedef enum {
    RIF_OBJECT_ARRAY = 1,
    RIF_OBJECT_STRUCT,
    RIF_OBJECT_ENUM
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

struct rif_object {
    rif_object_kind kind;
    const char *type_name;
    union {
        rif_array_data array;
        rif_struct_data record;
        rif_enum_data enumeration;
    } as;
};

static void rif_fail(const char *message);
static size_t rif_call_depth = 0;
static void **rif_allocations = NULL;
static size_t rif_allocation_count = 0;
static size_t rif_allocation_capacity = 0;
static size_t rif_allocated_bytes = 0;

static void rif_enter_function(void) {
    if (rif_call_depth >= 1023) {
        rif_fail("function call-depth limit (1024) exceeded");
    }
    ++rif_call_depth;
}

static void rif_leave_function(void) {
    if (rif_call_depth == 0) {
        rif_fail("invalid native call-frame state");
    }
    --rif_call_depth;
}

static void rif_fail(const char *message) {
    fprintf(stderr, "Rifa'i native runtime error: %s\n", message);
    exit(70);
}

static void rif_cleanup(void) {
    for (size_t index = 0; index < rif_allocation_count; ++index) {
        free(rif_allocations[index]);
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
        rif_fail("native cumulative allocation limit exceeded (256 MiB)");
    }
    void *memory = calloc(1, size);
    if (memory == NULL) rif_fail("native memory allocation failed");
    if (rif_allocation_count == rif_allocation_capacity) {
        size_t next_capacity = rif_allocation_capacity == 0 ? 32 : rif_allocation_capacity * 2;
        if (next_capacity < rif_allocation_capacity ||
            next_capacity > SIZE_MAX / sizeof(void *)) {
            free(memory);
            rif_fail("native allocation registry overflow");
        }
        void **next = (void **)realloc(rif_allocations, next_capacity * sizeof(void *));
        if (next == NULL) {
            free(memory);
            rif_fail("native allocation registry exhausted");
        }
        rif_allocations = next;
        rif_allocation_capacity = next_capacity;
    }
    rif_allocations[rif_allocation_count++] = memory;
    rif_allocated_bytes += size;
    return memory;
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
        rif_fail("integer bit limit (1000000) exceeded");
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

typedef struct {
    const char *text;
    rif_bigint value;
} rif_integer_constant;

static rif_integer_constant *rif_integer_constants = NULL;
static size_t rif_integer_constant_count = 0;
static size_t rif_integer_constant_capacity = 0;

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
        rif_fail("integer bit limit (1000000) exceeded");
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

static double rif_i_to_double(rif_bigint value) {
    double result = 0.0;
    for (size_t index = value.length; index > 0; --index) {
        result = result * 4294967296.0 + (double)value.limbs[index - 1];
    }
    if (value.sign < 0) result = -result;
    if (!isfinite(result)) rif_fail("integer cannot be represented as a finite float");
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
    if (left.sign == 0) return 0.0;
    size_t left_bits = rif_i_bit_length(&left);
    size_t right_bits = rif_i_bit_length(&right);
    size_t left_count = left_bits < 53 ? left_bits : 53;
    size_t right_count = right_bits < 53 ? right_bits : 53;
    uint64_t left_top = rif_i_top_bits(&left, left_count);
    uint64_t right_top = rif_i_top_bits(&right, right_count);
    double left_mantissa = (double)left_top / ldexp(1.0, (int)(left_count - 1));
    double right_mantissa = (double)right_top / ldexp(1.0, (int)(right_count - 1));
    int exponent = (int)(left_bits - 1) - (int)(right_bits - 1);
    double result = ldexp(left_mantissa / right_mantissa, exponent);
    if (left.sign != right.sign) result = -result;
    return rif_f_result(result);
}

static double rif_sqrt(double value) {
    if (value < 0.0) rif_fail("sqrt expects a non-negative value");
    return rif_f_result(sqrt(value));
}

static const char *rif_to_string_f64(double value) {
    if (!isfinite(value)) rif_fail("cannot format a non-finite float");
    char buffer[64];
    int length = snprintf(buffer, sizeof(buffer), "%.17g", value);
    if (length < 0 || (size_t)length >= sizeof(buffer)) rif_fail("could not format float as string");
    bool has_fraction = false;
    for (int index = 0; index < length; ++index) {
        if (buffer[index] == '.' || buffer[index] == 'e' || buffer[index] == 'E') {
            has_fraction = true; break;
        }
    }
    if (!has_fraction) { buffer[length++] = '.'; buffer[length++] = '0'; buffer[length] = '\0'; }
    char *result = (char *)rif_alloc((size_t)length + 1);
    memcpy(result, buffer, (size_t)length + 1);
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
    if (total > RIF_NATIVE_MAX_STRING_BYTES) rif_fail("string length limit (16777216 bytes) exceeded");
    char *result = (char *)rif_alloc(total + 1);
    memcpy(result, left, left_length);
    memcpy(result + left_length, right, right_length + 1);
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

static bool rif_value_matches(rif_value value, const char *expected) {
    if (strcmp(expected, "int") == 0) return value.kind == RIF_VALUE_INT;
    if (strcmp(expected, "float") == 0) return value.kind == RIF_VALUE_FLOAT;
    if (strcmp(expected, "bool") == 0) return value.kind == RIF_VALUE_BOOL;
    if (strcmp(expected, "string") == 0) return value.kind == RIF_VALUE_STRING;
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
    return object;
}

static rif_object *rif_array_new(const char *element_type, size_t count) {
    if (count > RIF_NATIVE_MAX_ARRAY_ITEMS) rif_fail("array item limit (1000000) exceeded");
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
    if (array->length >= RIF_NATIVE_MAX_ARRAY_ITEMS) rif_fail("array item limit (1000000) exceeded");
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

static const char *rif_value_to_string(rif_value value) {
    rif_string_builder builder = {NULL, 0, 0};
    rif_format_value(&builder, value, 0);
    return rif_sb_finish(&builder);
}

static void rif_print_value(rif_value value) {
    puts(rif_value_to_string(value));
}

#if RIF_NATIVE_ALLOW_FILE_IO
static char *rif_path_join(const char *left, const char *right) {
    size_t a = strlen(left), b = strlen(right);
    if (a + b + 2 > PATH_MAX) rif_fail("file path is too long");
    char *result = (char *)rif_alloc(a + b + 2);
    memcpy(result, left, a);
    if (a > 0 && left[a - 1] != '/') result[a++] = '/';
    memcpy(result + a, right, b + 1);
    return result;
}

static void rif_validate_relative_path(const char *path) {
    if (path == NULL || path[0] == '\0' || path[0] == '/' ||
        strchr(path, '\\') != NULL || strchr(path, ':') != NULL) {
        rif_fail("file path must be a non-empty relative path");
    }
    const char *segment = path;
    for (const char *cursor = path;; ++cursor) {
        if (*cursor == '/' || *cursor == '\0') {
            size_t length = (size_t)(cursor - segment);
            if (length == 2 && segment[0] == '.' && segment[1] == '.') {
                rif_fail("file path contains an invalid or escaping path segment");
            }
            segment = cursor + 1;
            if (*cursor == '\0') break;
        }
    }
}

static bool rif_path_inside_root(const char *root, const char *resolved) {
    size_t length = strlen(root);
    if (length == 1 && root[0] == '/') return resolved[0] == '/';
    if (strncmp(root, resolved, length) != 0) return false;
    return resolved[length] == '\0' || resolved[length] == '/';
}

static char *rif_resolve_existing(const char *relative, bool missing_ok) {
    rif_validate_relative_path(relative);
    char root[PATH_MAX];
    if (realpath(RIF_NATIVE_FILE_ROOT, root) == NULL) rif_fail("configured file root is unavailable");
    char *candidate = rif_path_join(root, relative);
    char resolved[PATH_MAX];
    if (realpath(candidate, resolved) == NULL) {
        if (missing_ok && (errno == ENOENT || errno == ENOTDIR)) return NULL;
        rif_fail("file does not exist or cannot be resolved");
    }
    if (!rif_path_inside_root(root, resolved)) rif_fail("file path escapes the configured file root");
    char *result = (char *)rif_alloc(strlen(resolved) + 1);
    strcpy(result, resolved);
    return result;
}

static bool rif_file_exists(const char *relative) {
    if (!RIF_NATIVE_ALLOW_FILE_IO) rif_fail("file I/O capability is disabled");
    char *path = rif_resolve_existing(relative, true);
    if (path == NULL) return false;
    struct stat status;
    if (stat(path, &status) != 0) {
        if (errno == ENOENT || errno == ENOTDIR) return false;
        rif_fail("could not inspect file");
    }
    return S_ISREG(status.st_mode);
}

static const char *rif_read_text(const char *relative) {
    if (!RIF_NATIVE_ALLOW_FILE_IO) rif_fail("file I/O capability is disabled");
    char *path = rif_resolve_existing(relative, false);
    FILE *handle = fopen(path, "rb");
    if (handle == NULL) rif_fail("could not open file for reading");
    if (fseek(handle, 0, SEEK_END) != 0) { fclose(handle); rif_fail("could not seek input file"); }
    long length = ftell(handle);
    if (length < 0 || (unsigned long)length > RIF_NATIVE_MAX_FILE_BYTES) {
        fclose(handle); rif_fail("file exceeds the configured read limit (1048576 bytes)");
    }
    if (fseek(handle, 0, SEEK_SET) != 0) { fclose(handle); rif_fail("could not rewind input file"); }
    char *content = (char *)rif_alloc((size_t)length + 1);
    size_t read_count = fread(content, 1, (size_t)length, handle);
    if (ferror(handle) || read_count != (size_t)length) { fclose(handle); rif_fail("could not read file"); }
    fclose(handle);
    if (memchr(content, '\0', read_count) != NULL) rif_fail("native strings do not support NUL bytes in file content");
    content[read_count] = '\0';
    if (!rif_utf8_valid((const unsigned char *)content)) rif_fail("file is not valid UTF-8 text");
    if (read_count > RIF_NATIVE_MAX_STRING_BYTES) rif_fail("string length limit exceeded");
    return content;
}

static bool rif_write_text(const char *relative, const char *content) {
    if (!RIF_NATIVE_ALLOW_FILE_IO) rif_fail("file I/O capability is disabled");
    rif_validate_relative_path(relative);
    size_t length = strlen(content);
    if (length > RIF_NATIVE_MAX_FILE_BYTES) rif_fail("file exceeds the configured write limit (1048576 bytes)");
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
    if (realpath(RIF_NATIVE_FILE_ROOT, root) == NULL) rif_fail("configured file root is unavailable");
    if (parent_relative[0] == '\0') {
        strcpy(parent, root);
    } else {
        char *parent_candidate = rif_path_join(root, parent_relative);
        if (realpath(parent_candidate, parent) == NULL) rif_fail("file parent directory does not exist");
    }
    if (!rif_path_inside_root(root, parent)) rif_fail("file path escapes the configured file root");
    char *target = rif_path_join(parent, filename);
    static unsigned long sequence = 0;
    char temporary[PATH_MAX];
    FILE *handle = NULL;
    for (unsigned attempt = 0; attempt < 32; ++attempt) {
        unsigned long token = ++sequence;
        int written = snprintf(temporary, sizeof(temporary), "%s/.rifai-native-%lu-%u.tmp", parent, token, attempt);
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
    return true;
}

#endif

