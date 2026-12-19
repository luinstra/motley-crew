---
name: kotlin
description: Use whenever a request involves Kotlin code or Kotlin-specific concepts. Triggers: writing/modifying .kt/.kts files; data classes, copy(), sealed classes/interfaces, value classes, @JvmInline; coroutines, async, structured concurrency, suspend functions; nullability (?., !!, requireNotNull, checkNotNull, elvis operator); extension functions; detekt/spotless linting issues; converting Java patterns to idiomatic Kotlin; Kotlin best practices. Trigger even when "Kotlin" isn't explicitly mentioned — if the request references Kotlin-specific syntax like data class, sealed interface, value class, coroutineScope, or null-safety operators.
---

# Kotlin Patterns

## Identifier Types

Use typed identifiers instead of raw types:

```kotlin
// DO: - Type-safe identifiers
@JvmInline
value class OrderId(val value: UUID)

@JvmInline
value class CustomerId(val value: Long)

fun findOrder(id: OrderId): Order?

// DON'T: - Raw types
fun findOrder(id: UUID): Order?
fun findOrder(id: Long): Order?  // Ambiguous!
```

## Sealed Classes & Interfaces

**Prefer `sealed interface` over `sealed class`** — interfaces allow implementing multiple sealed hierarchies and don't waste the single inheritance slot.

```kotlin
// DO: sealed interface (flexible)
sealed interface OrderStatus

// DON'T: sealed class (unless you need shared state)
sealed class OrderStatus
```

## Null Safety (Strict)

**`!!` (not-null assertion) is FORBIDDEN in main source code.** Use `requireNotNull`, `checkNotNull`, or refactor.

```kotlin
// DO: - Use requireNotNull (stdlib)
val id = requireNotNull(order.id) { "Order ID cannot be null" }

// DO: - Use checkNotNull for state checks
val user = checkNotNull(currentUser) { "User must be logged in" }

// DO: - Safe calls and elvis operator
val name = user?.profile?.displayName ?: "Unknown"

// DO: - let for nullable transformations
user?.let { processUser(it) }

// DON'T: FORBIDDEN in main src
val id = order.id!!  // NEVER do this

// EXCEPTION: Allowed in TESTS ONLY with comment
val result = response.body!! // Test: response is mocked to be non-null
```

## Extension Functions

```kotlin
// Good: Domain-specific extensions
fun Order.isShippable(): Boolean =
    status == OrderStatus.PAID && items.all { it.inStock }

// Good: Collection utilities
fun <T> List<T>.secondOrNull(): T? = getOrNull(1)

// Avoid: Extensions that should be methods
// DON'T: fun Order.save(repo: OrderRepository) - should be repo.save(order)
```

## Coroutines

### Structured Concurrency

Always use structured concurrency — never launch unstructured coroutines:

```kotlin
// DO: Structured — cancellation propagates, failures surface
suspend fun processOrders(orders: List<Order>) = coroutineScope {
    orders.map { order ->
        async { processOrder(order) }
    }.awaitAll()
}

// DON'T: Unstructured — fire-and-forget, leaks on failure
fun processOrders(orders: List<Order>) {
    orders.forEach { order ->
        GlobalScope.launch { processOrder(order) }  // NEVER do this
    }
}
```

### Suspend vs Blocking

Mark functions `suspend` when they perform I/O or call other suspend functions. Never block a coroutine with `Thread.sleep` or blocking I/O without switching dispatchers.

## Logging

Use a logging facade like kotlin-logging:

```kotlin
import io.github.oshai.kotlinlogging.KotlinLogging

private val logger = KotlinLogging.logger {}

// Usage
logger.info { "Processing order $orderId" }
logger.debug { "Details: $details" }
logger.error(exception) { "Failed to process order" }
```

## Testing

For comprehensive testing guidance, see the **sk:kotlin-testing** skill.

**Quick reference:**
- Use `TestIdProvider` for all IDs
- Use `TestDateTimeProvider` for all timestamps
- Never use `UUID.randomUUID()` or `now()` in tests

## Code Quality

### Imports

**Always import classes** - never use fully qualified names inline.

```kotlin
// DO: - import at top, use short name
import io.github.oshai.kotlinlogging.KotlinLogging

private val logger = KotlinLogging.logger {}

// DON'T: - inline fully qualified names
private val logger = io.github.oshai.kotlinlogging.KotlinLogging.logger {}
```

Exception: Name collisions - use import aliases (`import com.foo.User as ApiUser`).

### Formatting and Lint

```bash
./gradlew spotlessApply detekt
```

**Always run after completing a batch of edits**, not after every file.

### Detekt (Linting)

Key rules:
- Max 2 returns (guard clauses excluded)
- No `print`/`println` calls
- No wildcard imports
- No unused imports

**Avoid using @Suppress** to silence problems whenever practical.

## Checklist

When writing Kotlin code:

- [ ] Using typed identifiers (not raw Long/UUID)
- [ ] No `!!` in main src (use `checkNotNull`/`requireNotNull`)
- [ ] Prefer immutable data classes with `copy()`
- [ ] Tests use Kotest + MockK
- [ ] Run `./gradlew spotlessApply detekt` before committing
