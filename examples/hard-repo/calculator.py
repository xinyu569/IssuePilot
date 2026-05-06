def evaluate(expression):
    left, operator, right = expression.split()
    left_number = int(left)
    right_number = int(right)
    if operator == "+":
        return left_number + right_number
    if operator == "-":
        return left_number - right_number
    raise ValueError(f"Unsupported operator: {operator}")
