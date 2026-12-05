"""End-to-end Rifa'i source compilation through the direct IR pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass, replace
from pathlib import Path

from rifai.bytecode.module import BytecodeModule
from rifai.bytecode.optimizer import BytecodeOptimizer, OptimizationStats
from rifai.bytecode.verifier import BytecodeVerifier
from rifai.errors.diagnostics import Diagnostic, DiagnosticPhase
from rifai.frontend.ast_nodes import ImportDeclaration, Program, SourceSpan
from rifai.frontend.tokens import Token
from rifai.frontend.lexer import Lexer
from rifai.frontend.parser import Parser
from rifai.frontend.semantic import SemanticAnalyzer
from rifai.frontend.effect_system import EffectAnalysis, EffectAnalyzer
from rifai.frontend.generics import GenericSpecializer
from rifai.frontend.modules import ModuleResolver
from rifai.ir.analysis import IRAnalysis
from rifai.ir.model import IRModule
from rifai.ir.pipeline import IRPipeline
from rifai.ir.passes import IRPassStats


@dataclass(frozen=True, slots=True)
class CompilationResult:
    """Result of running the Rifa'i frontend, direct IR pipeline, and backend."""

    module: BytecodeModule | None
    diagnostics: tuple[Diagnostic, ...]
    optimization: OptimizationStats | None = None
    debug_symbols: dict[str, dict[int, tuple[str, str]]] = field(default_factory=dict)
    ir_module: IRModule | None = None
    ir_stats: IRPassStats | None = None
    ir_analysis: IRAnalysis | None = None
    ir_origin: str = "direct-ast"
    effect_analysis: EffectAnalysis | None = None

    @property
    def is_success(self) -> bool:
        """Return True when verified bytecode was successfully produced."""
        return self.module is not None and not self.diagnostics


class Compiler:
    """Compile Rifa'i source text through AST -> IR -> verified bytecode.

    The source compiler now creates IR directly from the semantically-bound AST.
    Compiler(optimize=False) disables both IR and target-bytecode optimizations
    while preserving verification and analysis. Set ir_optimize=True to
    explicitly enable the IR pass manager while leaving backend optimization off.
    """

    def __init__(
        self,
        *,
        optimize: bool = True,
        ir_optimize: bool | None = None,
    ) -> None:
        self.optimize = optimize
        self.ir_optimize = optimize if ir_optimize is None else ir_optimize

    @staticmethod
    def _remap_module_locations(value, line_offset: int, char_offset: int):
        """Translate AST token/spans into the flattened debug source coordinate space."""
        if isinstance(value, Token):
            return replace(
                value,
                line=value.line + line_offset,
                start_offset=value.start_offset + char_offset,
                end_offset=value.end_offset + char_offset,
            )
        if isinstance(value, SourceSpan):
            return replace(
                value,
                line=value.line + line_offset,
                start_offset=value.start_offset + char_offset,
                end_offset=value.end_offset + char_offset,
            )
        if isinstance(value, tuple):
            return tuple(
                Compiler._remap_module_locations(item, line_offset, char_offset)
                for item in value
            )
        if is_dataclass(value):
            return replace(
                value,
                **{
                    item.name: Compiler._remap_module_locations(
                        getattr(value, item.name), line_offset, char_offset
                    )
                    for item in fields(value)
                },
            )
        return value

    def _expand_imports(
        self,
        program: Program,
        source: str,
        source_name: str | None,
    ) -> tuple[Program, str, tuple[Diagnostic, ...]]:
        """Resolve module dependencies and bind qualified imports before semantics."""
        return ModuleResolver(self._remap_module_locations).expand(
            program,
            source,
            source_name,
        )

    def compile(
        self,
        source: str,
        *,
        source_name: str | None = None,
    ) -> CompilationResult:
        lex_result = Lexer(source).scan_tokens()
        if lex_result.has_errors:
            return CompilationResult(None, lex_result.diagnostics)

        parse_result = Parser(lex_result.tokens).parse()
        if parse_result.has_errors:
            return CompilationResult(None, parse_result.diagnostics)

        expanded_program, debug_source, import_diagnostics = self._expand_imports(
            parse_result.program,
            source,
            source_name,
        )
        if import_diagnostics:
            return CompilationResult(None, import_diagnostics)

        specialization_result = GenericSpecializer().specialize(expanded_program)
        if not specialization_result.is_valid:
            return CompilationResult(None, specialization_result.diagnostics)
        specialized_program = specialization_result.program

        semantic_result = SemanticAnalyzer().analyze(specialized_program)
        if not semantic_result.is_valid:
            return CompilationResult(None, semantic_result.diagnostics)

        effect_analysis = EffectAnalyzer().analyze(specialized_program, semantic_result)
        if effect_analysis.diagnostics:
            return CompilationResult(None, effect_analysis.diagnostics)
        semantic_result = replace(semantic_result, effect_analysis=effect_analysis)

        try:
            ir_result = IRPipeline().run_ast(
                specialized_program,
                semantic_result,
                source_name=source_name,
                source_text=debug_source,
                optimize=self.ir_optimize,
            )
        except (TypeError, ValueError, RuntimeError, KeyError, IndexError) as exc:
            diagnostic = Diagnostic(
                phase=DiagnosticPhase.BYTECODE,
                message=f"Direct AST-to-IR compilation failed: {exc}",
                line=1,
                column=1,
            )
            return CompilationResult(
                None,
                (diagnostic,),
                ir_origin="direct-ast",
                effect_analysis=effect_analysis,
            )

        module = ir_result.bytecode_module
        optimization: OptimizationStats | None = None

        # Keep the stack-machine cleanup pass as a backend-specific stage. All
        # language-level lowering and data-flow optimizations now happen in IR.
        if self.optimize:
            optimized = BytecodeOptimizer().optimize(module)
            module = optimized.module
            optimization = optimized.stats

        validation = BytecodeVerifier().verify(module)
        if not validation.is_valid:
            return CompilationResult(
                None,
                validation.diagnostics,
                optimization,
                ir_module=ir_result.ir_module,
                ir_stats=ir_result.stats,
                ir_analysis=ir_result.analysis,
                ir_origin=ir_result.source_kind,
                effect_analysis=effect_analysis,
            )

        symbols = module.debug_info.as_mapping() if module.debug_info else {}
        return CompilationResult(
            module=module,
            diagnostics=(),
            optimization=optimization,
            debug_symbols=symbols,
            ir_module=ir_result.ir_module,
            ir_stats=ir_result.stats,
            ir_analysis=ir_result.analysis,
            ir_origin=ir_result.source_kind,
            effect_analysis=effect_analysis,
        )
