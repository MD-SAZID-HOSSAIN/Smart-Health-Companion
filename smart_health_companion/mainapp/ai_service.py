import logging

import openai
from django.conf import settings
from typing import Dict, Any, Optional

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are a professional nutritionist and fitness expert. Create detailed, personalized weight loss plans "
    "based on user data. Always format your response as HTML with proper styling for better presentation."
)

# Shown above a report written by the backup model.
BACKUP_NOTE = (
    '<p style="background: #fff3cd; color: #856404; padding: 10px; border-radius: 8px;">'
    '<strong>Short backup report.</strong> Our main AI was busy, so a smaller one wrote this. '
    'It can make mistakes, so check it before you follow it.</p>\n'
)

NOTHING_ENTERED = {'', 'none', 'no', 'n/a', 'na', 'nil'}


def has_no_medical_limits(profile_data: Dict[str, Any]) -> bool:
    """True only when the user entered no health condition and no allergy."""
    texts = (profile_data.get('food_allergies'), profile_data.get('other_health_problems'))
    return not profile_data.get('health_problems') and all(
        str(text or '').strip().lower().rstrip('.') in NOTHING_ENTERED for text in texts)


class AIPlan:
    """
    AI Agent for generating personalized weight loss plans using OpenAI API
    """

    def __init__(self):
        """Initialize the AI service with OpenAI API key and base URL"""
        self.client = openai.OpenAI(
            api_key=settings.OPENAI_API_KEY or "not-configured",
            base_url=settings.OPENAI_BASE_URL,
            timeout=180,
            # A busy model is covered by the others; retrying only uses up the daily quota.
            max_retries=0,
        )

    def generate_plan(self, profile_data: Dict[str, Any]) -> Optional[str]:
        """
        Generate a personalized plan based on user profile data and target goal

        Args:
            profile_data: Dictionary containing user profile information

        Returns:
            The plan as HTML, or None if no model could produce one. Details of a
            failure go to the server log only.
        """
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": self._create_prompt(profile_data)}]
        # Both of these get the full request and write a detailed report.
        for model in (settings.OPENAI_MODEL, settings.OPENAI_SECOND_MODEL):
            if model:
                plan = self._ask(model, messages, reasoning={"enabled": False}, temperature=0.7)
                if plan:
                    return plan

        # The backup is a very small model. Its advice cannot be trusted around illness
        # or allergies, so those users keep their old report until a larger model answers.
        if not settings.OPENAI_BACKUP_MODEL or not has_no_medical_limits(profile_data):
            return None
        messages = [{"role": "user", "content": self._create_backup_prompt(profile_data)}]
        plan = self._ask(settings.OPENAI_BACKUP_MODEL, messages, reasoning={"effort": "low"}, temperature=0.3)
        return BACKUP_NOTE + plan if plan else None

    def _ask(self, model, messages, reasoning, temperature) -> Optional[str]:
        """One request to one model. None if it fails or returns nothing."""
        try:
            response = self.client.chat.completions.create(
                model=model,
                messages=messages,
                max_tokens=16000,
                temperature=temperature,
                # On OpenRouter, reasoning models otherwise spend most of max_tokens
                # "thinking": minutes of waiting and a report cut off half way.
                extra_body={"reasoning": reasoning} if "openrouter.ai" in settings.OPENAI_BASE_URL else None,
            )
            content = response.choices[0].message.content or ""
            return content.replace("```html", "").replace("```", "").strip() or None
        except Exception:
            logger.exception("AI plan generation failed with %s", model)
            return None

    def _create_backup_prompt(self, profile_data: Dict[str, Any]) -> str:
        """Short on purpose: the small backup model returns nothing to the full request."""
        gender = {'M': 'male', 'F': 'female'}.get(profile_data.get('gender'), 'not specified')
        goal = str(profile_data.get('goal') or 'improve_fitness').replace('_', ' ')
        return (
            "Write a short health plan as simple HTML (headings and lists only, under 400 words).\n"
            f"Person: age {profile_data.get('age')}, {gender}, {profile_data.get('height')} cm, "
            f"{profile_data.get('current_weight')} kg, target weight {profile_data.get('target_weight') or 'not set'} kg, "
            f"goal: {goal}, exercises at: {profile_data.get('exercise_place') or 'any place'}.\n"
            "Give: a day of meals, 3 days of exercise, sleep and water advice. "
            "Answer directly without long deliberation."
        )

    def _create_prompt(self, profile_data: Dict[str, Any]) -> str:
        """
        Create a detailed prompt for the AI based on user profile data

        Args:
            profile_data: User profile information

        Returns:
            Formatted prompt string
        """
        # Extract profile information
        age = profile_data.get('age', 'Not specified')
        height = profile_data.get('height', 'Not specified')
        current_weight = profile_data.get('current_weight', 'Not specified')
        target_weight = profile_data.get('target_weight', 'Not specified')
        gender = profile_data.get('gender', 'Not specified')
        goal = profile_data.get('goal', 'Not specified')
        exercise_place = profile_data.get('exercise_place', 'Not specified')
        activity_level = profile_data.get('activity_level', 'Not specified')
        food_allergies = profile_data.get('food_allergies', 'None')
        health_problems = profile_data.get('health_problems', [])
        other_health_problems = profile_data.get('other_health_problems', 'None')
        bmi = profile_data.get('bmi', 'Not calculated')

        # Format gender display
        gender_display = {
            'M': 'Male',
            'F': 'Female',
            'O': 'Other'
        }.get(gender, gender)

        # Format goal display
        goal_display = {
            'lose_weight': 'Lose Weight',
            'maintain_weight': 'Maintain Weight',
            'build_muscle': 'Gain Muscle',
            'both': 'Gain Muscle & Lose Fat',
            'improve_fitness': 'Improve Fitness'
        }.get(goal, goal)

        # Format exercise place display
        exercise_place_display = {
            'gym': 'Gym',
            'home': 'Home',
            'outdoor': 'Outdoor'
        }.get(exercise_place, exercise_place)

        # Format activity level display
        activity_level_display = {
            'sedentary': 'Sedentary – little or no exercise',
            'lightly_active': 'Lightly Active – light exercise 1–3 days/week',
            'moderately_active': 'Moderately Active – moderate exercise 3–5 days/week',
            'very_active': 'Very Active – hard exercise 6–7 days/week',
            'extra_active': 'Extra Active – intense training or physical job'
        }.get(activity_level, activity_level)

        # Optional daily log context
        daily_log: Optional[Dict[str, Any]] = profile_data.get('daily_log')
        log_text = ""
        if daily_log:
            # Build a concise deviation-aware snippet
            calories_str = f"{daily_log.get('calories')} kcal"
            rec_cal = daily_log.get('recommended_calories')
            if rec_cal is not None:
                calories_str += f" (recommended: {rec_cal} kcal)"

            sleep_str = f"{daily_log.get('sleep_hours')} hours"
            rec_sleep = daily_log.get('recommended_sleep')
            if rec_sleep is not None:
                sleep_str += f" (recommended: {rec_sleep} hours)"

            exercise_str = f"{daily_log.get('exercise_minutes')} minutes"

            log_text = f"""
            \nRecent daily log (date: {daily_log.get('date', 'latest')}):
            - Calories consumed: {calories_str}
            - Sleep: {sleep_str}
            - Exercise: {exercise_str}

            If there is a deviation from recommended values, adjust the plan for the next 1–2 weeks to gently guide the user back on track, keeping safety and sustainability as top priorities. Provide concrete, actionable adjustments to meals, portions, and training volume/intensity.
            """

        # Optional estimated goal timeline
        goal_timeline_weeks = profile_data.get('goal_timeline_weeks')
        goal_timeline_months = profile_data.get('goal_timeline_months')
        timeline_text = ""
        if goal_timeline_weeks is not None:
            if isinstance(goal_timeline_weeks, str):
                timeline_text = f"\nEstimated time to goal: {goal_timeline_weeks}."
            else:
                months_text = f" (~{goal_timeline_months} months)" if goal_timeline_months is not None else ""
                timeline_text = f"\nEstimated time to reach target based on safe calorie adjustments: ~{goal_timeline_weeks} weeks{months_text}."

        # Dynamic plan duration requirement using estimated time
        if goal_timeline_weeks is None:
            plan_duration_requirement = "Create a detailed 3 to 4 month weight loss plan"
        elif isinstance(goal_timeline_weeks, str):
            plan_duration_requirement = "Create a realistic plan focused on maintenance and optimization aligned with the user's current status"
        else:
            approx_months_text = f" (~{goal_timeline_months} months)" if goal_timeline_months is not None else ""
            plan_duration_requirement = f"Create a detailed plan for approximately {goal_timeline_weeks} weeks{approx_months_text}"

        prompt = f"""
        Create a comprehensive, personalized weight loss plan for the following user profile:

        **Personal Information:**
        - Age: {age} years
        - Height: {height} cm
        - Current Weight: {current_weight} kg
        - Target Weight: {target_weight if target_weight != 'Not specified' else 'Not specified'} kg
        - Gender: {gender_display}
        - BMI: {bmi if bmi != 'Not calculated' else 'Not calculated'}

        **Health Goals:**
        - Primary Goal: {goal_display}

        **Exercise Preferences:**
        - Exercise Place: {exercise_place_display}
        - Activity Level: {activity_level_display}

        **Health Considerations:**
        - Food Allergies: {food_allergies}
        - Health Problems: {', '.join(health_problems) if health_problems else 'None'}
        - Other Health Issues: {other_health_problems}

        **Requirements:**
        1. {plan_duration_requirement}
        2. Include specific meal recommendations (breakfast, lunch, dinner, snacks)
        3. Provide exercise plan for 3 or 4 days a week suitable for their profile
        4. Include hydration and sleep guidelines
        5. Add progress tracking suggestions with weekly milestones aligned to the timeline
        6. Consider their food allergies and health conditions
        7. Make it realistic and sustainable, keeping safe rates of change
        8. Format everything as HTML with proper styling, headings, and structure
        9. Use a professional, encouraging tone
        10. No need for an Introduction.

        Please format the response as HTML with CSS styling for better presentation. Use appropriate headings, lists, and styling to make it visually appealing and easy to read.
        Make sure all the styles are inline, so that they don't interfere with the styling of the page this will be embedded in.
        NOTE: ALL STYLES SHOULD BE INLINE.

        {log_text}
        {timeline_text}
        """

        return prompt

