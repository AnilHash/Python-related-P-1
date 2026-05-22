def greet(name:str)-> str:
    return f"Hello {name}"

names:list[str]=['Alice',22]
greeting = greet(names[1])
print(greeting)

numbers = [1,2,3,4]
kv_cache = {'k':'v','me':'anil'}
doubled = [n * 2 for n in numbers]
evens = [n for n in numbers if n % 2 == 0]
upper_map = {k: v.upper() for k, v in kv_cache}
print(doubled)
print(evens)
print(upper_map)