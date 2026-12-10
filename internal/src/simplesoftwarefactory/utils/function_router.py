# Documentation
"""
Function Router

This file creates a base class for functions with several interchangeable backends, called engines.

A feature with several engines exposes one public function, which routes each call to the chosen engine. A router
subclass lists the engines: each one is a method, named for its engine, that imports the engine's function and returns
it, so a heavy backend loads only when its engine runs. Code names an engine by its route method, which the type
checker and the IDE can see, and configuration names it by the method's name as a string.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

# Regular imports
from inspect import Parameter, isfunction, signature
from typing import Callable, Generic, TypeVar


# Output type every engine of a router returns
Output = TypeVar("Output")

# An engine choice: its route method in code, or its name in configuration
EngineChoice = str | Callable[..., object]


# Route an engine choice to its engine function
class FunctionRouterBase(Generic[Output]):
    """
    Base class for routing an engine choice to its engine function.

    Subclass it with the engines' output type, and define one method per engine, named for the engine, that imports
    the engine's function and returns it.
    """

    # List the engines this router can run
    @classmethod
    def list_engines(cls) -> List[str]:
        """
        List the names of the router's engines.

        --- Returns ---
            Names of the route methods, sorted.
        """

        # Collect the public methods defined on the subclass
        names_engine = sorted(name for name, value in vars(cls).items() if isfunction(value) and name[0] != "_")

        # Return output
        return names_engine

    # Return the function of the chosen engine
    def route(self, engine: EngineChoice) -> Callable[..., Output]:
        """
        Load the chosen engine and return its function.

        --- Arguments ---
        engine
            Engine to load, as its route method or its name.
        --- Returns ---
            The engine's function, ready to call.
        """

        # Name the chosen engine, given by its name or by its route method
        names_engine = self.list_engines()
        name_engine: str | None
        if isinstance(engine, str):
            name_engine = engine
        else:
            name_engine = next((name for name in names_engine if vars(type(self))[name] is engine), None)

        # Fail on an engine this router does not have
        if name_engine is None or name_engine not in names_engine:
            raise ValueError(f"{type(self).__name__} has no engine {engine!r}; its engines are {names_engine}")

        # Load the engine's function
        load_engine: Callable[[], Callable[..., Output]] = getattr(self, name_engine)
        function = load_engine()

        # Return output
        return function

    # Run the chosen engine
    def __call__(self, *args: object, engine: EngineChoice, **kwargs: object) -> Output:
        """
        Run the chosen engine with the given arguments.

        --- Arguments ---
        engine
            Engine to run, as its route method or its name.
        --- Returns ---
            The engine's output.
        """

        # Load and run the engine
        function = self.route(engine=engine)
        output   = function(*args, **kwargs)

        # Return output
        return output

    # Check that every engine accepts the public function's shared arguments
    def check_engines(self, reference: Callable[..., object]) -> None:
        """
        Load every engine and check that it accepts each argument of the public function, other than `engine`.

        --- Arguments ---
        reference
            The public function that routes to these engines.
        """

        # Collect the shared argument names
        kinds_variadic = (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)
        parameters     = signature(reference).parameters.values()
        names_shared   = [p.name for p in parameters if p.kind not in kinds_variadic and p.name != "engine"]

        # Fail on the first engine missing a shared argument
        for name_engine in self.list_engines():
            parameters_engine = signature(self.route(engine=name_engine)).parameters
            names_missing     = [name for name in names_shared if name not in parameters_engine]
            if names_missing:
                raise TypeError(f"{type(self).__name__} engine {name_engine!r} does not accept {names_missing}")


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test."""

    # Import test tools
    import pytest

    # Define two engines that greet by name
    def greet_formal(*, name: str) -> str:
        return f"Good day, {name}."

    def greet_casual(*, name: str, is_excited: bool = False) -> str:
        return f"Hey {name}{'!' if is_excited else '.'}"

    # Define a router over the two engines
    class GreetRouter(FunctionRouterBase[str]):

        # Load the formal engine
        def formal(self) -> Callable[..., str]:
            return greet_formal

        # Load the casual engine
        def casual(self) -> Callable[..., str]:
            return greet_casual

    # Define the public function that routes to them
    def greet(name: str, *, engine: EngineChoice = GreetRouter.formal, **options: object) -> str:
        greeting = router(name=name, engine=engine, **options)
        return greeting

    # Route by method, by name, and with an engine's own option
    router = GreetRouter()
    assert GreetRouter.list_engines() == ["casual", "formal"]
    assert greet(name="Ada") == "Good day, Ada."
    assert greet(name="Ada", engine="casual") == "Hey Ada."
    assert greet(name="Ada", engine=GreetRouter.casual, is_excited=True) == "Hey Ada!"

    # Reject an engine the router does not have
    with pytest.raises(ValueError):
        greet(name="Ada", engine="shouting")
    with pytest.raises(ValueError):
        greet(name="Ada", engine=greet_formal)

    # Accept engines that share the public arguments, and reject one that does not
    router.check_engines(reference=greet)

    class BrokenRouter(FunctionRouterBase[str]):

        # Load an engine that takes no name
        def silent(self) -> Callable[..., str]:
            return lambda: ""

    with pytest.raises(TypeError):
        BrokenRouter().check_engines(reference=greet)

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
