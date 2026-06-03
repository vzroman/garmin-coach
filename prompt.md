Learn how /home/roman/WORKTEMP/202606/GARMIN/python-garminconnect application works. Learn the skills specification /home/roman/WORKTEMP/202606/GARMIN/python-garminconnect/codex-garmin-skills.md

Do web reseacrh, learn how to create skills for OpenClaw. Find an openclaw instance at root@161.97.149.242 password: 48kbFdC2lHCF. The opanclaw is deployed in a docker container there. It already has a primitive garmin relevant skills. Learn how they work and delete them (save a backup).

Implement all the skills defined in the specification for openclaw agent in /home/roman/WORKTEMP/202606/GARMIN/garmin-coach. For deployment and testing use an instance at root@161.97.149.242.

This is a substantial work that needs detailed planning, decomposition, deployment and testing approach.
Delegate the tasks to subagents. You are the main agent. You are responsible for the result. The workflow:
* spawn a Planner subagent with a task to create a plan of development. Each phase must not be too big, don't bite off more than you can chew
* review the plan, negotiate and fix pitfals
* implement the plan phase by phase:
  - spawn a Developer subagent with a task. It must test the implemented skills itself. Each skill must be tested against the real openclaw instance. Use /home/roman/.openclaw/IMPLEMENTATION/SKILLS_LAYER1/OPENCLAW-RUNTIME-VERIFICATION.md as an example how it may be done. The exit criteria is: agent really sees and uses the skill for a relevant question and following the skill it really gives a data driven answer.
  - start a Reviewer to review the results. If some isssues are found, return to the Developer
 - do final phase review yourself

when you need to login to garmin account ask me, provide the command what to execute