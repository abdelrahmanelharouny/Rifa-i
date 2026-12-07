from __future__ import annotations

from dataclasses import replace

import pytest

from rifai import Compiler, VirtualMachine
from rifai.bytecode import BytecodeSerializer, BytecodeVerifier, Instruction, Opcode
from rifai.bytecode.module import ACTORS_FORMAT_VERSION
from rifai.native import NativeBackendUnsupported, NativeCompiler
from rifai.formatter import format_source


def _compile(source: str):
    result = Compiler(optimize=False).compile(
        source,
        source_name="phase56-actor-language.rif",
    )
    assert result.is_success, result.diagnostics
    assert result.module is not None
    assert result.ir_module is not None
    return result


def test_actor_spawn_ask_send_and_v11_bytecode_roundtrip() -> None:
    compiled = _compile(
        """
actor Counter {
    state value: int = 0;

    fn add(self: Self, amount: int) -> int {
        self.value = self.value + amount;
        return self.value;
    }

    fn current(self: Self) -> int {
        return self.value;
    }
}
let counter: Actor<Counter> = spawn Counter();
print(ask counter.add(5));
send counter.add(3);
print(ask counter.current());
"""
    )

    assert compiled.module.format_version == ACTORS_FORMAT_VERSION
    assert len(compiled.module.actor_definitions) == 1
    assert VirtualMachine().execute(compiled.module).output == ("5", "8")

    encoded = BytecodeSerializer.to_bytes(compiled.module)
    decoded = BytecodeSerializer.from_bytes(encoded)
    assert decoded == compiled.module
    assert BytecodeVerifier().verify(decoded).is_valid


def test_actor_state_is_private_per_instance() -> None:
    compiled = _compile(
        """
actor Counter {
    state value: int = 0;
    fn add(self: Self, amount: int) -> int {
        self.value = self.value + amount;
        return self.value;
    }
    fn current(self: Self) -> int { return self.value; }
}
let first = spawn Counter();
let second = spawn Counter();
print(ask first.add(4));
print(ask second.add(9));
print(ask first.current());
print(ask second.current());
"""
    )
    assert VirtualMachine().execute(compiled.module).output == ("4", "9", "4", "9")


def test_actor_mailbox_is_fifo_and_send_is_drained_before_vm_returns() -> None:
    compiled = _compile(
        """
actor Accumulator {
    state total: int = 0;
    fn add(self: Self, value: int) -> void {
        self.total = self.total + value;
    }
    fn current(self: Self) -> int { return self.total; }
}
let worker = spawn Accumulator();
send worker.add(2);
send worker.add(3);
send worker.add(7);
print(ask worker.current());
"""
    )
    assert VirtualMachine().execute(compiled.module).output == ("12",)


def test_actor_can_send_to_another_actor_using_a_sendable_actor_reference() -> None:
    compiled = _compile(
        """
actor Worker {
    state total: int = 0;
    fn add(self: Self, value: int) -> void {
        self.total = self.total + value;
    }
    fn current(self: Self) -> int { return self.total; }
}
actor Forwarder {
    state calls: int = 0;
    fn forward(self: Self, target: Actor<Worker>, value: int) -> int {
        self.calls = self.calls + 1;
        send target.add(value);
        return self.calls;
    }
}
let worker = spawn Worker();
let forwarder = spawn Forwarder();
print(ask forwarder.forward(worker, 17));
print(ask worker.current());
"""
    )
    assert VirtualMachine().execute(compiled.module).output == ("1", "17")


def test_actor_messages_can_run_inside_structured_task_children() -> None:
    compiled = _compile(
        """
actor Counter {
    state value: int = 0;
    fn add(self: Self, amount: int) -> int {
        self.value = self.value + amount;
        return self.value;
    }
}
task fn update(counter: Actor<Counter>, amount: int) -> int {
    return ask counter.add(amount);
}
let counter = spawn Counter();
scope {
    let first: Task<int> = spawn update(counter, 3);
    let second: Task<int> = spawn update(counter, 4);
    print(await first);
    print(await second);
}
"""
    )
    assert VirtualMachine().execute(compiled.module).output == ("3", "7")


def test_actor_message_contracts_reject_unknown_messages_and_wrong_arguments() -> None:
    invalid_sources = (
        """
actor Counter {
    state value: int = 0;
    fn current(self: Self) -> int { return self.value; }
}
let counter = spawn Counter();
ask counter.missing();
""",
        """
actor Counter {
    state value: int = 0;
    fn add(self: Self, amount: int) -> int { return self.value + amount; }
}
let counter = spawn Counter();
ask counter.add("wrong");
""",
        """
actor Counter {
    state value: int = 0;
    fn add(self: Self, amount: int) -> int { return self.value + amount; }
}
let counter = spawn Counter();
ask counter.add();
""",
        """
actor Counter {
    state value: int = 0;
    fn current(self: Self) -> int { return self.value; }
}
let value: int = 1;
send value.current();
""",
    )
    for source in invalid_sources:
        result = Compiler(optimize=False).compile(source, source_name="invalid-actor-message.rif")
        assert not result.is_success
        assert result.diagnostics


def test_actor_ask_cannot_target_void_messages() -> None:
    source = """
actor Counter {
    state value: int = 0;
    fn add(self: Self, amount: int) -> void { self.value = self.value + amount; }
}
let counter = spawn Counter();
ask counter.add(1);
"""
    result = Compiler(optimize=False).compile(source, source_name="invalid-actor-ask.rif")
    assert not result.is_success
    assert any("returns void; use 'send'" in item.message for item in result.diagnostics)


def test_actor_handler_cannot_synchronously_ask_another_actor() -> None:
    source = """
actor Worker {
    state value: int = 0;
    fn current(self: Self) -> int { return self.value; }
}
actor Supervisor {
    state jobs: int = 0;
    fn inspect(self: Self, worker: Actor<Worker>) -> int {
        return ask worker.current();
    }
}
"""
    result = Compiler(optimize=False).compile(source, source_name="nested-actor-ask.rif")
    assert not result.is_success
    assert any("cannot synchronously 'ask'" in item.message for item in result.diagnostics)


def test_actor_handler_failure_is_propagated_after_one_way_send() -> None:
    compiled = _compile(
        """
actor Fragile {
    state count: int = 0;
    fn fail(self: Self) -> int {
        return 1 % 0;
    }
}
let worker = spawn Fragile();
send worker.fail();
"""
    )
    with pytest.raises(Exception, match="Actor Fragile"):
        VirtualMachine().execute(compiled.module)


def test_actor_state_requires_sendable_primitive_values_and_literal_defaults() -> None:
    invalid_sources = (
        """
struct Hidden { value: int, }
actor Bad {
    state hidden: Hidden = Hidden(1);
    fn get(self: Self) -> int { return 1; }
}
""",
        """
actor Bad {
    state value: int = 1 + 2;
    fn get(self: Self) -> int { return self.value; }
}
""",
        """
actor Bad {
    state callback: fn() -> int = fn() -> int { return 1; };
    fn get(self: Self) -> int { return 1; }
}
""",
    )
    for source in invalid_sources:
        result = Compiler(optimize=False).compile(source, source_name="invalid-actor-state.rif")
        assert not result.is_success
        assert result.diagnostics


def test_actor_bytecode_verifier_rejects_forged_handler_and_unknown_actor_opcode() -> None:
    compiled = _compile(
        """
actor Counter {
    state value: int = 0;
    fn current(self: Self) -> int { return self.value; }
}
let counter = spawn Counter();
print(ask counter.current());
"""
    )
    actor = compiled.module.actor_definitions[0]
    forged_actor = replace(
        actor,
        methods=(
            replace(actor.methods[0], function_name="__rifai_actor_Counter_missing"),
        ),
    )
    forged = replace(compiled.module, actor_definitions=(forged_actor,))
    validation = BytecodeVerifier().verify(forged)
    assert not validation.is_valid
    assert any("does not match its private handler" in item.message for item in validation.diagnostics)

    main = replace(
        compiled.module.main,
        instructions=tuple(
            Instruction(Opcode.ACTOR_NEW, "MissingActor", item.location)
            if item.opcode is Opcode.ACTOR_NEW else item
            for item in compiled.module.main.instructions
        ),
    )
    unknown = replace(compiled.module, main=main)
    validation = BytecodeVerifier().verify(unknown)
    assert not validation.is_valid
    assert any("unknown actor" in item.message.lower() for item in validation.diagnostics)


def test_native_backend_accepts_scalar_actor_ir_with_an_explicit_safe_subset() -> None:
    compiled = _compile(
        """
actor Counter {
    state value: float = 0.0;
    fn add(self: Self, amount: float) -> float {
        self.value = self.value + amount;
        return self.value;
    }
}
let counter = spawn Counter();
print(ask counter.add(2.0));
"""
    )
    generated = NativeCompiler(worker_count=2).emit_c(compiled.ir_module)
    assert "rif_actor_handler_0" in generated
    assert "rif_actor_ask" in generated
    assert "rif_actor_drain_all" in generated


def test_native_backend_rejects_non_scalar_actor_state_and_messages() -> None:
    compiled = _compile(
        """
actor Counter {
    state value: int = 0;
    fn current(self: Self) -> int { return self.value; }
}
let counter = spawn Counter();
print(ask counter.current());
"""
    )
    with pytest.raises(NativeBackendUnsupported, match="float/bool state fields"):
        NativeCompiler().emit_c(compiled.ir_module)


def test_actor_gc_roots_debug_snapshots_and_host_lifecycle_are_observable() -> None:
    compiled = _compile(
        """
actor Counter {
    state value: int = 0;
    fn add(self: Self, amount: int) -> int {
        self.value = self.value + amount;
        return self.value;
    }
    fn current(self: Self) -> int { return self.value; }
}
let counter = spawn Counter();
print(ask counter.add(1));
print(ask counter.add(1));
print(ask counter.add(1));
"""
    )
    from rifai.vm import ActorStatus
    from rifai.vm.runtime import ActorRef

    snapshots = []
    vm = VirtualMachine(gc_enabled=True, gc_threshold=1)
    result = vm.execute(compiled.module, on_instruction=snapshots.append)

    assert result.output == ("1", "2", "3")
    assert vm.actor_system is not None
    reference = result.globals["counter"]
    assert isinstance(reference, ActorRef)
    assert vm.actor_system.status(reference) is ActorStatus.RUNNING

    actor_snapshots = [
        actor
        for snapshot in snapshots
        for actor in snapshot.actor_snapshots
    ]
    assert actor_snapshots
    assert any(item.actor_type == "Counter" and item.status is ActorStatus.RUNNING for item in actor_snapshots)
    assert any(
        name == "counter" and isinstance(value, ActorRef)
        for snapshot in snapshots
        for name, value in snapshot.globals
    )

    vm.actor_system.stop(reference, graceful=True)
    assert vm.actor_system.status(reference) is ActorStatus.STOPPED


def test_actor_metadata_is_included_in_bytecode_disassembly() -> None:
    from rifai.bytecode import disassemble

    compiled = _compile(
        """
actor Counter {
    state value: int = 0;
    fn increment(self: Self) -> int {
        self.value = self.value + 1;
        return self.value;
    }
}
let counter = spawn Counter();
print(ask counter.increment());
"""
    )
    listing = disassemble(compiled.module)
    assert "Actors:" in listing
    assert "Actor: Counter" in listing
    assert "state value: int" in listing
    assert "message increment() -> int" in listing


def test_sendable_struct_messages_are_copied_and_non_sendable_structs_are_rejected() -> None:
    compiled = _compile(
        """
struct Point { x: int, y: int, }
impl Sendable for Point;
actor Collector {
    state total: int = 0;
    fn add(self: Self, point: Point) -> void {
        self.total = self.total + point.x + point.y;
    }
    fn current(self: Self) -> int { return self.total; }
}
let collector = spawn Collector();
let point = Point(7, 10);
send collector.add(point);
point.x = 100;
point.y = 100;
print(ask collector.current());
"""
    )
    assert VirtualMachine().execute(compiled.module).output == ("17",)

    non_sendable = """
struct Point { x: int, }
actor Collector {
    state total: int = 0;
    fn add(self: Self, point: Point) -> void {
        self.total = self.total + point.x;
    }
}
let collector = spawn Collector();
let point = Point(7);
send collector.add(point);
"""
    result = Compiler(optimize=False).compile(non_sendable, source_name="non-sendable-actor-message.rif")
    assert not result.is_success
    assert any("not Sendable" in item.message for item in result.diagnostics)



def test_actor_and_task_source_formatting_is_stable_and_compilable() -> None:
    source = """
actor Counter{
state value:int=0;
fn add(self:Self,amount:int)->int{
self.value=self.value+amount;
return self.value;
}
}
task fn delayed(counter:Actor<Counter>)->int{return ask counter.add(1);}
let counter:Actor<Counter> = spawn Counter();
scope{
let pending:Task<int> = spawn delayed(counter);
send counter.add(3);
print(await pending);
}
"""
    formatted = format_source(source)
    assert "actor Counter" in formatted
    assert "task fn delayed" in formatted
    assert "let counter: Actor < Counter > = spawn Counter();" in formatted
    assert "send counter.add(3);" in formatted
    assert "ask counter.add(1)" in formatted
    assert format_source(formatted) == formatted

    compiled = Compiler(optimize=False).compile(
        formatted,
        source_name="phase56-actor-formatting.rif",
    )
    assert compiled.is_success, compiled.diagnostics



def test_actor_message_effects_flow_into_caller_and_bytecode_metadata() -> None:
    source = """
actor Reader {
    state reads: int = 0;
    fn load(self: Self, path: string) -> string {
        return read_text(path);
    }
}
fn request(reader: Actor<Reader>, path: string) -> string {
    return ask reader.load(path);
}
let reader = spawn Reader();
let value = ask reader.load("private.txt");
"""
    # Inspect the binding path separately from final compilation so this test
    # distinguishes AST traversal, semantic binding, and call-graph propagation.
    from rifai.frontend.ast_nodes import ActorAskExpression, FunctionDeclaration, MethodCallExpression
    from rifai.frontend.effect_system import EffectAnalyzer, _walk_nodes
    from rifai.frontend.generics import GenericSpecializer
    from rifai.frontend.lexer import Lexer
    from rifai.frontend.parser import Parser
    from rifai.frontend.semantic import SemanticAnalyzer

    lexed = Lexer(source).scan_tokens()
    assert not lexed.has_errors, lexed.diagnostics
    parsed = Parser(lexed.tokens).parse()
    assert not parsed.has_errors, parsed.diagnostics
    specialized = GenericSpecializer().specialize(parsed.program)
    assert specialized.is_valid, specialized.diagnostics
    semantic = SemanticAnalyzer().analyze(specialized.program)
    assert semantic.is_valid, semantic.diagnostics

    request_declarations = [
        item for item in specialized.program.declarations
        if isinstance(item, FunctionDeclaration) and item.name == "request"
    ]
    assert len(request_declarations) == 1
    request_decl = request_declarations[0]
    actor_asks = [
        item for item in _walk_nodes(request_decl.body)
        if isinstance(item, ActorAskExpression)
    ]
    assert len(actor_asks) == 1
    method_calls = [
        item for item in _walk_nodes(request_decl.body, skip_lambdas=True)
        if isinstance(item, MethodCallExpression)
        and id(item) in semantic.actor_method_bindings
    ]
    assert len(method_calls) == 1
    method = semantic.actor_method_bindings.get(id(actor_asks[0].call))
    assert method is not None
    assert method_calls[0] is actor_asks[0].call
    assert method.function_name
    handler_names = {
        item.name for item in specialized.program.declarations
        if isinstance(item, FunctionDeclaration)
    }
    assert method.function_name in handler_names

    effect_analysis = EffectAnalyzer().analyze(specialized.program, semantic)
    inferred = dict(effect_analysis.function_effects)
    assert method.function_name in inferred
    assert "FileRead" in inferred[method.function_name]
    assert {"FileRead", "State"}.issubset(set(inferred["request"]))

    compiled = Compiler(optimize=False).compile(
        source,
        source_name="actor-effect-propagation.rif",
    )
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None
    assert compiled.ir_module is not None
    assert compiled.effect_analysis is not None

    source_effects = dict(compiled.effect_analysis.function_effects)
    assert {"FileRead", "State"}.issubset(set(source_effects["request"]))
    assert "State" in compiled.effect_analysis.entry_effects
    ir_request = next(item for item in compiled.ir_module.functions if item.name == "request")
    assert {"FileRead", "State"}.issubset(set(ir_request.effects))

    request = next(item for item in compiled.module.functions if item.name == "request")
    assert {"FileRead", "State"}.issubset(set(request.effects))

    actor = compiled.module.actor_definitions[0]
    assert {"FileRead"}.issubset(set(actor.methods[0].effects))
    assert {"FileRead", "State"}.issubset(set(compiled.module.required_effects))


def test_actor_message_effects_cannot_escape_caller_effect_contract() -> None:
    source = """
actor Reader {
    state reads: int = 0;
    fn load(self: Self, path: string) -> string {
        return read_text(path);
    }
}
fn request(reader: Actor<Reader>, path: string) -> string !{State} {
    return ask reader.load(path);
}
"""
    result = Compiler(optimize=False).compile(
        source,
        source_name="actor-effect-contract.rif",
    )
    assert not result.is_success
    assert any(
        "Effect contract violation in 'request'" in item.message
        and "FileRead" in item.message
        for item in result.diagnostics
    )



def test_actor_creation_requires_state_effect_capability() -> None:
    source = """
actor Counter {
    state value: int = 0;
    fn current(self: Self) -> int { return self.value; }
}
fn create() -> Actor<Counter> !{} {
    return spawn Counter();
}
"""
    result = Compiler(optimize=False).compile(
        source,
        source_name="actor-create-effect-contract.rif",
    )
    assert not result.is_success
    assert any(
        "Effect contract violation in 'create'" in item.message
        and "State" in item.message
        for item in result.diagnostics
    )



def test_sendable_aggregates_can_carry_same_system_actor_references() -> None:
    compiled = _compile(
        """
actor Worker {
    state total: int = 0;
    fn add(self: Self, amount: int) -> void {
        self.total = self.total + amount;
    }
    fn current(self: Self) -> int { return self.total; }
}
struct Delivery {
    primary: Actor<Worker>,
    replicas: Actor<Worker>[],
}
impl Sendable for Delivery;
actor Broker {
    state forwarded: int = 0;
    fn forward(self: Self, delivery: Delivery, amount: int) -> int {
        self.forwarded = self.forwarded + 1;
        send delivery.primary.add(amount);
        send delivery.replicas[0].add(amount);
        return self.forwarded;
    }
}
let worker = spawn Worker();
let broker = spawn Broker();
let delivery = Delivery(worker, [worker]);
print(ask broker.forward(delivery, 4));
print(ask worker.current());
"""
    )
    assert VirtualMachine().execute(compiled.module).output == ("1", "8")



def test_bytecode_verifier_reconstructs_actor_handler_effect_edges() -> None:
    compiled = _compile(
        """
actor Reader {
    state reads: int = 0;
    fn load(self: Self, path: string) -> string {
        return read_text(path);
    }
}
let reader = spawn Reader();
print(ask reader.load("private.txt"));
"""
    )
    module = compiled.module
    assert module is not None
    assert BytecodeVerifier().verify(module).is_valid
    assert "FileRead" in module.required_effects

    forged_entry = replace(
        module,
        required_effects=tuple(
            item for item in module.required_effects if item != "FileRead"
        ),
    )
    validation = BytecodeVerifier().verify(forged_entry)
    assert not validation.is_valid
    assert any(
        "Module required_effects under-reports" in item.message
        and "FileRead" in item.message
        for item in validation.diagnostics
    )

    actor = module.actor_definitions[0]
    method = actor.methods[0]
    handler = next(
        item for item in module.functions
        if item.name == method.function_name
    )
    underreported_effects = tuple(
        item for item in handler.effects if item != "FileRead"
    )
    forged_handler = replace(handler, effects=underreported_effects)
    forged_method = replace(method, effects=underreported_effects)
    forged_actor = replace(actor, methods=(forged_method,))
    forged_functions = tuple(
        forged_handler if item.name == handler.name else item
        for item in module.functions
    )
    forged_handler_module = replace(
        module,
        functions=forged_functions,
        actor_definitions=(forged_actor,),
    )
    validation = BytecodeVerifier().verify(forged_handler_module)
    assert not validation.is_valid
    assert any(
        f"Function '{handler.name}' effect metadata under-reports" in item.message
        and "FileRead" in item.message
        for item in validation.diagnostics
    )
